from datetime import datetime
import notify

P = [
    {"id": "1", "date": "2026-12-16T10:00:00", "amount": 50000, "payer": "ООО А", "purpose": "Оплата", "payer_inn": "7701000001"},
    {"id": "2", "date": "2026-12-16T11:00:00", "amount": 1000, "payer": "ООО Б", "purpose": ""},
    {"id": "3", "date": "2026-08-01", "amount": 1000, "payer": "ООО А", "purpose": ""},
    {"id": "4", "date": "2026-12-16T12:00:00", "amount": 7, "payer": "ООО А", "purpose": ""},
    {"id": "5", "date": "2026-12-16", "amount": 15000, "payer": "ООО В", "purpose": "По счету 12", "payer_inn": "7702000002"},
    {"id": "6", "date": "2026-12-16", "amount": 99000, "payer": "Свой перевод", "purpose": "Перевод между счетами", "payer_inn": "5000000000"},
]
M = {"ООО А": "Иван", "ООО Б": "Исключить"}
OWN = {"5000000000"}
since = datetime(2026, 12, 16)

# Отбор: пропускаем id=2 (Исключить), id=3 (старый), id=4 (уже отправлен), id=6 (внутренний перевод)
r = notify.select_new(P, M, {"4"}, since, own_inns=OWN)
assert [p["id"] for p in r] == ["1", "5"], r

# Расчёт суммы за декабрь 2026: 50000 + 7 + 15000 = 65007 (без Исключить, без августа, без внутреннего перевода)
month_sum = notify.calc_month_total(P, M, 2026, 12, own_inns=OWN)
assert month_sum == 65007.0, month_sum

# Форматирование с временем и без времени (documentProcessDate)
msg_dt = notify.build_message(P[0], "Иван", month_sum)
assert "50 000,00 ₽" in msg_dt and "Иван" in msg_dt and "16.12.2026 10:00" in msg_dt
assert "65 007,00 ₽" in msg_dt

msg_d = notify.build_message(P[4], None, month_sum)
assert "16.12.2026\n" in msg_d and "не назначен" in msg_d

# Dry run
sent = notify.send_notifications(P, M, {"4"}, since, month_sum, dry_run=True, own_inns=OWN)
assert sent == ["1", "5"], sent
print("OK")
