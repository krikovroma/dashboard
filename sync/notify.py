"""Telegram-уведомления о поступлениях от клиентов для tochka-dashboard-sync.

Использует только стандартную библиотеку Python 3.12 (без внешних зависимостей).
Секреты и ID чата/топика в код не добавляются:
- токен передаётся явно, через переменную TG_BOT_TOKEN (привязка Lockbox)
  или загружается через load_telegram_token() из Lockbox по TG_LOCKBOX_SECRET_ID;
- ID чата и топика берутся из переменных окружения TG_CHAT_ID и TG_THREAD_ID.
По умолчанию dry_run=True: сообщения не отправляются.
"""
import json
import os
import re
import urllib.request
from datetime import date, datetime

EXCLUDE_RE = re.compile(r"^исключить", re.IGNORECASE)


def load_telegram_token(iam_token=None, secret_id=None, key="token"):
    """Возвращает токен бота из TG_BOT_TOKEN или из Yandex Lockbox."""
    env_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    if env_token:
        return env_token
    sid = secret_id or os.environ.get("TG_LOCKBOX_SECRET_ID", "").strip()
    if not (iam_token and sid):
        raise ValueError("Не задан TG_BOT_TOKEN или пара (iam_token, TG_LOCKBOX_SECRET_ID)")
    req = urllib.request.Request(
        f"https://payload.lockbox.api.cloud.yandex.net/lockbox/v1/secrets/{sid}/payload",
        headers={"Authorization": f"Bearer {iam_token}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.load(r)
    for entry in data.get("entries", []):
        if entry.get("key") == key:
            return entry["textValue"].strip()
    raise KeyError(f"Ключ {key!r} не найден в секрете Lockbox")


def fmt_money(x):
    return f"{float(x):,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def _parse_dt(val):
    """Возвращает (datetime, has_time)."""
    if isinstance(val, datetime):
        return val, True
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day), False
    s = str(val).strip()
    has_time = "T" in s or " " in s
    if re.match(r"^\d{2}\.\d{2}\.\d{4}", s):
        fmt = "%d.%m.%Y %H:%M" if has_time else "%d.%m.%Y"
        return datetime.strptime(s[:16 if has_time else 10], fmt), has_time
    return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None), has_time


def _lookup_manager(p, managers):
    """Ищет менеджера сначала по ИНН (ключ листа «Клиенты»), затем по названию плательщика."""
    inn = str(p.get("payer_inn") or "").strip()
    if inn and inn in managers:
        return managers[inn]
    payer = str(p.get("payer") or "").strip()
    if payer and payer in managers:
        return managers[payer]
    return ""


def is_excluded(p, managers):
    mgr = _lookup_manager(p, managers)
    return bool(mgr and EXCLUDE_RE.match(mgr.strip()))


def is_internal_transfer(p, own_inns=None):
    """Проверяет, является ли платёж внутренним переводом (по ИНН плательщика)."""
    if not own_inns:
        return False
    inn = str(p.get("payer_inn") or "").strip()
    return bool(inn and inn in own_inns)


def build_message(p, manager, month_total):
    dt, has_time = _parse_dt(p["date"])
    dt_str = f"{dt:%d.%m.%Y %H:%M}" if has_time else f"{dt:%d.%m.%Y}"
    lines = [
        "💰 Поступление",
        f"Сумма: {fmt_money(p['amount'])}",
        f"Клиент: {p['payer']}",
        f"Менеджер: {manager or 'не назначен'}",
        f"Дата: {dt_str}",
    ]
    if p.get("purpose"):
        lines.append(f"Назначение: {str(p['purpose']).strip()[:300]}")
    lines.append(f"За месяц: {fmt_money(month_total)}")
    return "\n".join(lines)


def calc_month_total(payments, managers, year, month, own_inns=None):
    """Считает выручку за указанный (year, month) без «Исключить» и внутренних переводов."""
    total = 0.0
    for p in payments:
        try:
            dt, _ = _parse_dt(p["date"])
        except Exception:
            continue
        if dt.year != year or dt.month != month:
            continue
        if is_excluded(p, managers):
            continue
        if is_internal_transfer(p, own_inns):
            continue
        total += float(p["amount"])
    return total


def select_new(payments, managers, already_sent, since, own_inns=None):
    """Отбирает новые платежи для уведомления.

    payments: dicts {id, date, amount, payer, purpose?, payer_inn?}
    managers: {inn_or_payer: manager}
    already_sent: set строковых id
    since: datetime или date, раньше которого уведомления не шлём
    own_inns: set собственных ИНН для фильтрации внутренних переводов
    """
    since_dt, _ = _parse_dt(since)
    out = []
    for p in payments:
        pid = str(p["id"]).strip()
        if not pid or pid in already_sent:
            continue
        dt, _ = _parse_dt(p["date"])
        if dt < since_dt:
            continue
        if is_excluded(p, managers):
            continue
        if is_internal_transfer(p, own_inns):
            continue
        out.append(p)
    return out


def send(token, text, chat_id=None, thread_id=None):
    cid = chat_id if chat_id is not None else os.environ.get("TG_CHAT_ID")
    tid = thread_id if thread_id is not None else (int(os.environ.get("TG_THREAD_ID", "0")) or None)
    if not cid:
        raise ValueError("Не задан TG_CHAT_ID")
    payload = {"chat_id": cid, "text": text}
    if tid is not None:
        payload["message_thread_id"] = tid
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        body,
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def send_notifications(payments, managers, already_sent, since, month_total_fn,
                       token=None, dry_run=True, own_inns=None,
                       chat_id=None, thread_id=None):
    """Отправляет уведомления и возвращает (sent_ids, previews).

    month_total_fn: число ИЛИ функция (year, month) -> float.
    """
    sent = []
    previews = []
    for p in select_new(payments, managers, already_sent, since, own_inns=own_inns):
        dt, _ = _parse_dt(p["date"])
        mt = month_total_fn(dt.year, dt.month) if callable(month_total_fn) else float(month_total_fn)
        mgr = _lookup_manager(p, managers)
        text = build_message(p, mgr, mt)
        previews.append(text)
        if dry_run:
            print("[DRY RUN]\n" + text + "\n")
        else:
            send(token, text, chat_id=chat_id, thread_id=thread_id)
        sent.append(str(p["id"]).strip())
    return sent, previews
