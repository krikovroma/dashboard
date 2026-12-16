"""Yandex Cloud Function tochka-dashboard-sync: Точка Банк -> Google Sheets -> Telegram.

Секреты и идентификаторы в код не добавляются — задаются в настройках функции:
- TOCHKA_TOKEN (привязка Lockbox) или TOCHKA_LOCKBOX_SECRET_ID (+ ключ TOCHKA_TOKEN)
- GOOGLE_SA_JSON (привязка Lockbox google-sheets-sync-key / sa_json)
- GOOGLE_SPREADSHEET_ID (ID «Технической таблицы для дашбордов»)
- TG_BOT_TOKEN (привязка Lockbox telegram-controbot-token / token)
- TG_CHAT_ID, TG_THREAD_ID
- SYNC_DRY_RUN ("1" по умолчанию — без записи в Google Sheets)
- TG_DRY_RUN ("1" по умолчанию — без отправки в Telegram)
- TG_NOTIFY_SINCE (YYYY-MM-DD; по умолчанию сегодня по МСК — защита от рассылки истории)
- OWN_INNS (опционально, собственные ИНН через запятую для фильтра внутренних переводов)
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import notify

MSK = timezone(timedelta(hours=3))
BACKFILL_FLOOR = date(2026, 8, 24)
OVERLAP_DAYS = 7
MAX_WINDOW_DAYS = 30
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_windows(start: date, end: date, max_days: int = MAX_WINDOW_DAYS):
    """Разбивает [start, end] на окна длиной не более max_days дней (включительно)."""
    if start > end:
        return []
    windows = []
    cur = start
    step = timedelta(days=max_days - 1)
    while cur <= end:
        nxt = min(cur + step, end)
        windows.append((cur, nxt))
        cur = nxt + timedelta(days=1)
    return windows


def parse_sheet_date(val) -> date | None:
    if isinstance(val, (int, float)) and 30000 < val < 80000:
        return date(1899, 12, 30) + timedelta(days=int(val))
    s = str(val or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})", s)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def parse_amount(val) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val or "").replace("\xa0", "").replace(" ", "").replace(",", ".").strip()
    try:
        return float(s)
    except ValueError:
        return 0.0


def extract_payment(tx: dict) -> dict | None:
    """Извлекает проведённое рублёвое поступление Credit / Booked из транзакции Точки."""
    if tx.get("creditDebitIndicator") != "Credit":
        return None
    if tx.get("status") != "Booked":
        return None
    tid = str(tx.get("transactionId") or "").strip()
    if not tid:
        return None

    amt_obj = tx.get("Amount") or {}
    currency = str(amt_obj.get("currency") or amt_obj.get("Currency") or "").upper()
    if currency and currency != "RUB":
        return None
    amount = parse_amount(amt_obj.get("amount") if "amount" in amt_obj else amt_obj.get("Amount"))
    if amount <= 0:
        return None

    raw_date = (
        tx.get("documentProcessDate")
        or tx.get("bookingDateTime")
        or tx.get("valueDateTime")
        or ""
    )
    d = parse_sheet_date(raw_date)
    if not d:
        return None
    date_str = d.isoformat()
    notify_date = str(raw_date).strip() if ("T" in str(raw_date) or " " in str(raw_date)) else date_str

    debtor = tx.get("DebtorParty") or tx.get("Debtor") or {}
    payer = str(debtor.get("name") or debtor.get("Name") or "").strip()
    inn = str(
        debtor.get("inn")
        or debtor.get("INN")
        or debtor.get("taxId")
        or debtor.get("identification")
        or ""
    ).strip()
    purpose = str(tx.get("description") or tx.get("remittanceInformation") or "").strip()

    return {
        "id": tid,
        "date": date_str,
        "notify_date": notify_date,
        "amount": round(amount, 2),
        "payer_inn": inn,
        "payer": payer,
        "purpose": purpose,
    }


def _http_json(url: str, method: str = "GET", headers: dict | None = None, body=None, timeout: int = 20):
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = body
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else {})


def get_google_access_token(sa_info: dict) -> str:
    """Получает OAuth2 access_token по JSON-ключу сервисного аккаунта Google (RS256 JWT)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    now = int(time.time())
    token_uri = sa_info.get("token_uri") or "https://oauth2.googleapis.com/token"
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    claims = _b64url(json.dumps({
        "iss": sa_info["client_email"],
        "scope": SHEETS_SCOPE,
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }).encode("utf-8"))
    signing_input = f"{header}.{claims}".encode("ascii")
    private_key = serialization.load_pem_private_key(
        sa_info["private_key"].encode("utf-8"), password=None
    )
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    assertion = f"{header}.{claims}.{_b64url(signature)}"

    form = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion,
    })
    _, data = _http_json(
        token_uri,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=form,
    )
    return data["access_token"]


class SheetsClient:
    def __init__(self, spreadsheet_id: str, access_token: str):
        self.spreadsheet_id = spreadsheet_id
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        self.base = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values"

    def get_values(self, rng: str) -> list[list]:
        q = urllib.parse.quote(rng, safe="")
        _, data = _http_json(f"{self.base}/{q}?valueRenderOption=UNFORMATTED_VALUE", headers=self.headers)
        return data.get("values") or []

    def append_rows(self, rng: str, rows: list[list]):
        if not rows:
            return
        q = urllib.parse.quote(rng, safe="")
        url = f"{self.base}/{q}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS"
        _http_json(url, method="POST", headers=self.headers, body={"values": rows})

    def update_range(self, rng: str, rows: list[list]):
        q = urllib.parse.quote(rng, safe="")
        url = f"{self.base}/{q}?valueInputOption=RAW"
        _http_json(url, method="PUT", headers=self.headers, body={"values": rows})


def load_tochka_token(context) -> str:
    env_token = os.environ.get("TOCHKA_TOKEN", "").strip()
    if env_token:
        return env_token
    secret_id = os.environ.get("TOCHKA_LOCKBOX_SECRET_ID", "").strip()
    if not secret_id:
        raise ValueError("Не задан TOCHKA_TOKEN или TOCHKA_LOCKBOX_SECRET_ID")
    iam_token = context.token["access_token"]
    _, secret = _http_json(
        f"https://payload.lockbox.api.cloud.yandex.net/lockbox/v1/secrets/{secret_id}/payload",
        headers={"Authorization": f"Bearer {iam_token}", "Accept": "application/json"},
    )
    return next(x["textValue"] for x in secret["entries"] if x["key"] == "TOCHKA_TOKEN").strip()


def _tochka_request(path: str, token: str, body=None):
    conn = http.client.HTTPSConnection("enter.tochka.com", timeout=15)
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        conn.request(
            "POST" if body is not None else "GET",
            "/uapi/open-banking/v1.0" + path,
            json.dumps(body) if body is not None else None,
            headers,
        )
        res = conn.getresponse()
        raw = res.read()
        if res.status not in (200, 201, 202):
            return res.status, {}
        return res.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


def fetch_tochka_payments(token: str, start: date, end: date) -> tuple[list[dict], dict]:
    """Тянет проведённые рублёвые поступления по всем активным рублёвым счетам окнами до 30 дней."""
    status, data = _tochka_request("/accounts", token)
    if status != 200:
        raise RuntimeError(f"Tochka /accounts HTTP {status}")
    accounts = (data.get("Data") or {}).get("Account") or []
    active = [a for a in accounts if a.get("status") == "Enabled" and a.get("currency") == "RUB"]
    windows = make_windows(start, end, MAX_WINDOW_DAYS)

    meta = {
        "enabled_rub_accounts": len(active),
        "windows": len(windows),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "failed_windows": 0,
    }
    if not active or not windows:
        return [], meta

    tasks = [(a["accountId"], w0, w1) for a in active for (w0, w1) in windows]

    def fetch_one(task):
        aid, w0, w1 = task
        st_code, report = _tochka_request(
            "/statements",
            token,
            {
                "Data": {
                    "Statement": {
                        "accountId": aid,
                        "startDateTime": w0.isoformat(),
                        "endDateTime": w1.isoformat(),
                    }
                }
            },
        )
        if st_code not in (200, 201, 202):
            return None
        st = (report.get("Data") or {}).get("Statement")
        if not st:
            return None
        sid = (st[0] if isinstance(st, list) else st).get("statementId")
        if not sid:
            return None
        path = "/accounts/" + urllib.parse.quote(aid, safe="") + "/statements/" + urllib.parse.quote(sid, safe="")
        for delay in (1, 2, 3, 4, 5):
            time.sleep(delay)
            f_code, f_rep = _tochka_request(path, token)
            if f_code != 200:
                continue
            f_st = (f_rep.get("Data") or {}).get("Statement")
            if not f_st:
                continue
            f_st = f_st[0] if isinstance(f_st, list) else f_st
            if f_st.get("status") == "Ready" or "Transaction" in f_st:
                return f_st.get("Transaction") or []
        return None

    payments = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for rows in pool.map(fetch_one, tasks):
            if rows is None:
                meta["failed_windows"] += 1
                continue
            for tx in rows:
                p = extract_payment(tx)
                if p:
                    payments.append(p)
    return payments, meta


def parse_existing_bank(rows: list[list]) -> tuple[list[dict], set[str], date | None]:
    """Разбирает строки Банк!A2:F -> (payments, existing_ids, last_date)."""
    payments = []
    existing_ids = set()
    last_date = None
    for r in rows:
        if not r:
            continue
        d = parse_sheet_date(r[0] if len(r) > 0 else "")
        amt = parse_amount(r[1] if len(r) > 1 else 0)
        inn = str(r[2]).strip() if len(r) > 2 and r[2] is not None else ""
        payer = str(r[3]).strip() if len(r) > 3 and r[3] is not None else ""
        purpose = str(r[4]).strip() if len(r) > 4 and r[4] is not None else ""
        tid = str(r[5]).strip() if len(r) > 5 and r[5] is not None else ""
        if tid:
            existing_ids.add(tid)
        if d:
            if last_date is None or d > last_date:
                last_date = d
            if amt > 0:
                payments.append({
                    "id": tid,
                    "date": d.isoformat(),
                    "amount": amt,
                    "payer_inn": inn,
                    "payer": payer,
                    "purpose": purpose,
                })
    return payments, existing_ids, last_date


def parse_existing_clients(rows: list[list]) -> tuple[set[str], dict[str, str]]:
    """Разбирает строки Клиенты!A2:C -> (known_inns, managers_map)."""
    known_inns = set()
    managers = {}
    for r in rows:
        if not r:
            continue
        inn = str(r[0]).strip() if len(r) > 0 and r[0] is not None else ""
        name = str(r[1]).strip() if len(r) > 1 and r[1] is not None else ""
        mgr = str(r[2]).strip() if len(r) > 2 and r[2] is not None else ""
        if inn:
            known_inns.add(inn)
            if mgr:
                managers[inn] = mgr
        if name and mgr and name not in managers:
            managers[name] = mgr
    return known_inns, managers


def parse_store_sent_ids(rows: list[list]) -> tuple[set[str], int | None]:
    """Ищет ключ tg_sent_ids в _dashboard_store!A:B -> (set_ids, 1_based_row_index)."""
    for idx, r in enumerate(rows, start=1):
        if r and str(r[0]).strip() == "tg_sent_ids":
            raw = str(r[1]).strip() if len(r) > 1 and r[1] is not None else "[]"
            try:
                items = json.loads(raw)
                return {str(x).strip() for x in items if str(x).strip()}, idx
            except Exception:
                return set(), idx
    return set(), None


def plan_sync(existing_bank_rows, existing_client_rows, fetched_payments):
    """Чистая функция планирования записи: без побочных эффектов, удобно тестировать."""
    existing_payments, existing_ids, last_date = parse_existing_bank(existing_bank_rows)
    known_inns, managers = parse_existing_clients(existing_client_rows)

    seen_ids = set(existing_ids)
    new_payments = []
    for p in fetched_payments:
        pid = str(p["id"]).strip()
        if not pid or pid in seen_ids:
            continue
        seen_ids.add(pid)
        new_payments.append(p)

    new_payments.sort(key=lambda x: (x["date"], x["id"]))

    new_bank_rows = [
        [p["date"], p["amount"], p["payer_inn"], p["payer"], p["purpose"], p["id"]]
        for p in new_payments
    ]

    seen_inns = set(known_inns)
    new_client_rows = []
    for p in new_payments:
        inn = p["payer_inn"]
        if inn and inn not in seen_inns:
            seen_inns.add(inn)
            new_client_rows.append([inn, p["payer"], ""])

    return {
        "existing_payments": existing_payments,
        "last_date": last_date,
        "managers": managers,
        "new_payments": new_payments,
        "new_bank_rows": new_bank_rows,
        "new_client_rows": new_client_rows,
    }


def _flag(name: str, default: bool, event: dict | None = None) -> bool:
    if isinstance(event, dict) and name in event:
        val = event[name]
        if isinstance(val, bool):
            return val
        return str(val).strip().lower() not in ("0", "false", "no", "")
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "")


def handler(event, context):
    now_msk = datetime.now(MSK)
    sync_dry_run = _flag("SYNC_DRY_RUN", True, event)
    tg_dry_run = _flag("TG_DRY_RUN", True, event)
    own_inns = {x.strip() for x in os.environ.get("OWN_INNS", "").split(",") if x.strip()}
    notify_since = os.environ.get("TG_NOTIFY_SINCE", "").strip() or now_msk.date().isoformat()

    result = {
        "ok": False,
        "sync_dry_run": sync_dry_run,
        "tg_dry_run": tg_dry_run,
        "notify_since": notify_since,
    }

    try:
        spreadsheet_id = os.environ["GOOGLE_SPREADSHEET_ID"].strip()
        sa_info = json.loads(os.environ["GOOGLE_SA_JSON"])
        access_token = get_google_access_token(sa_info)
        sheets = SheetsClient(spreadsheet_id, access_token)

        bank_rows = sheets.get_values("Банк!A2:F")
        client_rows = sheets.get_values("Клиенты!A2:C")
        store_rows = sheets.get_values("_dashboard_store!A:B")

        replay_date = (event.get("REPLAY_DATE") or "").strip() if isinstance(event, dict) else ""
        if replay_date:
            existing_payments, _, _ = parse_existing_bank(bank_rows)
            _, managers = parse_existing_clients(client_rows)
            sent_ids_set, store_row_idx = parse_store_sent_ids(store_rows)
            day_payments = [p for p in existing_payments if p["date"] == replay_date]
            tg_token = None
            if not tg_dry_run:
                tg_token = notify.load_telegram_token(
                    iam_token=getattr(context, "token", {}).get("access_token")
                )
            sent_now, _ = notify.send_notifications(
                day_payments,
                managers,
                sent_ids_set,
                replay_date,
                lambda y, m: notify.calc_month_total(existing_payments, managers, y, m, own_inns=own_inns),
                token=tg_token,
                dry_run=tg_dry_run,
                own_inns=own_inns,
            )
            if not tg_dry_run and sent_now:
                merged = list(sent_ids_set) + [x for x in sent_now if x not in sent_ids_set]
                merged = merged[-1000:]
                payload_str = json.dumps(merged, ensure_ascii=False)
                if store_row_idx is not None:
                    sheets.update_range(f"_dashboard_store!A{store_row_idx}:B{store_row_idx}", [["tg_sent_ids", payload_str]])
                else:
                    sheets.append_rows("_dashboard_store!A:B", [["tg_sent_ids", payload_str]])
            result["replay_date"] = replay_date
            result["matched_rows"] = len(day_payments)
            result["tg_would_send" if tg_dry_run else "tg_sent"] = len(sent_now)
            result["ok"] = True
            return result

        _, _, last_date = parse_existing_bank(bank_rows)
        start_date = BACKFILL_FLOOR
        if last_date is not None:
            start_date = max(BACKFILL_FLOOR, last_date - timedelta(days=OVERLAP_DAYS))
        end_date = now_msk.date()

        tochka_token = load_tochka_token(context)
        fetched, fetch_meta = fetch_tochka_payments(tochka_token, start_date, end_date)
        result["fetch"] = fetch_meta
        result["fetched_total"] = len(fetched)

        plan = plan_sync(bank_rows, client_rows, fetched)
        result["existing_bank_rows"] = len(bank_rows)
        result["last_bank_date"] = last_date.isoformat() if last_date else None
        result["new_bank_rows"] = len(plan["new_bank_rows"])
        result["new_client_rows"] = len(plan["new_client_rows"])
        if plan["new_payments"]:
            result["new_min_date"] = plan["new_payments"][0]["date"]
            result["new_max_date"] = plan["new_payments"][-1]["date"]

        if not sync_dry_run:
            sheets.append_rows("Банк!A:F", plan["new_bank_rows"])
            sheets.append_rows("Клиенты!A:C", plan["new_client_rows"])
            sheets.update_range(
                "Банк!G1:H1",
                [["Синхронизация", now_msk.strftime("%Y-%m-%d %H:%M MSK")]],
            )
            result["written_to_sheets"] = True
        else:
            result["written_to_sheets"] = False

        sent_ids_set, store_row_idx = parse_store_sent_ids(store_rows)
        all_payments = plan["existing_payments"] + plan["new_payments"]
        tg_candidates = [
            {**p, "date": p.get("notify_date") or p["date"]}
            for p in plan["new_payments"]
        ]

        tg_token = None
        if not tg_dry_run:
            tg_token = notify.load_telegram_token(
                iam_token=getattr(context, "token", {}).get("access_token")
            )

        sent_now, _ = notify.send_notifications(
            tg_candidates,
            plan["managers"],
            sent_ids_set,
            notify_since,
            lambda y, m: notify.calc_month_total(all_payments, plan["managers"], y, m, own_inns=own_inns),
            token=tg_token,
            dry_run=tg_dry_run,
            own_inns=own_inns,
        )
        result["tg_would_send" if tg_dry_run else "tg_sent"] = len(sent_now)

        if not tg_dry_run and sent_now:
            merged = list(sent_ids_set) + [x for x in sent_now if x not in sent_ids_set]
            merged = merged[-1000:]
            payload_str = json.dumps(merged, ensure_ascii=False)
            if store_row_idx is not None:
                sheets.update_range(f"_dashboard_store!A{store_row_idx}:B{store_row_idx}", [["tg_sent_ids", payload_str]])
            else:
                sheets.append_rows("_dashboard_store!A:B", [["tg_sent_ids", payload_str]])

        result["ok"] = True
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"

    return result
