from datetime import datetime
import notify

P = [
    {"id": "1", "date": "2026-12-16T10:00:00", "amount": 50000, "payer": "ООО А", "purpose": "Оплата"},
    {"id": "2", "date": "2026-12-16T11:00:00", "amount": 1000, "payer": "ООО Б", "purpose": ""},
    {"id": "3", "date": "2026-08-01T11:00:00", "amount": 1000, "payer": "ООО А", "purpose": ""},
    {"id": "4", "date": "2026-12-16T12:00:00", "amount": 7, "payer": "ООО А", "purpose": ""},
]
M = {"ООО А": "Иван", "ООО Б": "Исключить"}
since = datetime(2026, 12, 16)

r = notify.select_new(P, M, {"4"}, since)
assert [p["id"] for p in r] == ["1"], r
msg = notify.build_message(P[0], "Иван", 123456.5)
assert "50 000,00 ₽" in msg and "Иван" in msg and "16.12.2026 10:00" in msg
assert notify.send_notifications(P, M, set(), since, 1, dry_run=True) == ["1", "4"]
print("OK")
