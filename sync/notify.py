"""Telegram-уведомления о поступлениях от клиентов.

Секреты (токен) сюда не пишем: функция получает токен из Lockbox
(секрет telegram-controbot-token, ключ token) и передаёт в send_notifications.
По умолчанию dry_run=True: ничего не отправляется.
"""
import json
import urllib.request
from datetime import datetime

import os
CHAT_ID = os.environ.get("TG_CHAT_ID")  # id группы, задаётся в настройках функции, не в репозитории
THREAD_ID = int(os.environ.get("TG_THREAD_ID", "0")) or None  # топик «Болталка»
EXCLUDE = "Исключить"


def fmt_money(x):
    return f"{x:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def build_message(p, manager, month_total):
    dt = p["date"]
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    lines = [
        "💰 Поступление",
        f"Сумма: {fmt_money(p['amount'])}",
        f"Клиент: {p['payer']}",
        f"Менеджер: {manager or 'не назначен'}",
        f"Дата: {dt:%d.%m.%Y %H:%M}",
    ]
    if p.get("purpose"):
        lines.append(f"Назначение: {p['purpose'][:300]}")
    lines.append(f"За месяц: {fmt_money(month_total)}")
    return "\n".join(lines)


def select_new(payments, managers, already_sent, since):
    """payments: dicts {id,date,amount,payer,purpose}; managers: {payer: manager};
    already_sent: set id; since: datetime, раньше которого не уведомляем."""
    out = []
    for p in payments:
        pid = str(p["id"])
        if pid in already_sent:
            continue
        dt = p["date"]
        if isinstance(dt, str):
            dt = datetime.fromisoformat(dt)
        if dt < since:
            continue
        if managers.get(p["payer"]) == EXCLUDE:
            continue
        out.append(p)
    return out


def send(token, text):
    payload = {"chat_id": CHAT_ID, "text": text}
    if THREAD_ID is not None:
        payload["message_thread_id"] = THREAD_ID
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", body,
        {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def send_notifications(payments, managers, already_sent, since, month_total,
                       token=None, dry_run=True):
    """Возвращает список id, помеченных как отправленные."""
    sent = []
    for p in select_new(payments, managers, already_sent, since):
        text = build_message(p, managers.get(p["payer"]), month_total)
        if dry_run:
            print("[DRY RUN]\n" + text + "\n")
        else:
            send(token, text)
        sent.append(str(p["id"]))
    return sent
