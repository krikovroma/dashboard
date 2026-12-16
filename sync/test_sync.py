from datetime import date
import index

# 0. Парсинг дат Google Sheets (строки ISO, DD.MM.YYYY и серийные числа UNFORMATTED_VALUE)
assert index.parse_sheet_date("2026-08-24") == date(2026, 8, 24)
assert index.parse_sheet_date("24.08.2026") == date(2026, 8, 24)
assert index.parse_sheet_date(46258) == date(2026, 8, 24)

# 1. Окна по 30 дней с 24.08.2026 по 16.12.2026
wins = index.make_windows(date(2026, 8, 24), date(2026, 12, 16), 30)
assert wins[0] == (date(2026, 8, 24), date(2026, 9, 22)), wins[0]
assert wins[-1][1] == date(2026, 12, 16), wins[-1]
for a, b in wins:
    assert (b - a).days + 1 <= 30
# Непрерывность окон
for i in range(len(wins) - 1):
    assert (wins[i + 1][0] - wins[i][1]).days == 1

# 2. Извлечение только Credit / Booked / RUB с положительной суммой
txs = [
    {
        "transactionId": "1001",
        "creditDebitIndicator": "Credit",
        "status": "Booked",
        "documentProcessDate": "2026-12-15",
        "Amount": {"amount": "45000.50", "currency": "RUB"},
        "DebtorParty": {"name": "ООО Альфа", "inn": "0123456789"},
        "description": "Оплата по счету 10",
    },
    {
        "transactionId": "1002",
        "creditDebitIndicator": "Debit",
        "status": "Booked",
        "documentProcessDate": "2026-12-15",
        "Amount": {"amount": "5000", "currency": "RUB"},
        "DebtorParty": {"name": "Поставщик", "inn": "7700000001"},
    },
    {
        "transactionId": "1003",
        "creditDebitIndicator": "Credit",
        "status": "Pending",
        "documentProcessDate": "2026-12-15",
        "Amount": {"amount": "10000", "currency": "RUB"},
        "DebtorParty": {"name": "ООО Бета", "inn": "7700000002"},
    },
    {
        "transactionId": "1004",
        "creditDebitIndicator": "Credit",
        "status": "Booked",
        "documentProcessDate": "2026-12-16",
        "Amount": {"amount": 20000, "currency": "RUB"},
        "DebtorParty": {"name": "ООО Гамма", "inn": "7700000003"},
        "description": "Фулфилмент декабрь",
    },
]
extracted = [p for tx in txs if (p := index.extract_payment(tx))]
assert [p["id"] for p in extracted] == ["1001", "1004"], extracted
assert extracted[0]["payer_inn"] == "0123456789"  # ведущий ноль сохранён строкой

# 3. Планирование записи: дедупликация с Банком и внутри батча, сохранение менеджеров
existing_bank = [
    ["2026-08-24", 30000, "0123456789", "ООО Альфа", "Старый платеж", "0999"],
    ["2026-12-15", 45000.5, "0123456789", "ООО Альфа", "Оплата по счету 10", "1001"],
]
existing_clients = [
    ["0123456789", "ООО Альфа", "Сизова Анна"],
]
# Передаём дубль 1001 и дважды 1004
plan = index.plan_sync(existing_bank, existing_clients, extracted + [extracted[1]])
assert len(plan["new_bank_rows"]) == 1, plan["new_bank_rows"]
assert plan["new_bank_rows"][0] == ["2026-12-16", 20000.0, "7700000003", "ООО Гамма", "Фулфилмент декабрь", "1004"]
# Новый клиент добавляется с пустым менеджером, существующий 0123456789 не тронут
assert plan["new_client_rows"] == [["7700000003", "ООО Гамма", ""]], plan["new_client_rows"]
assert plan["managers"]["0123456789"] == "Сизова Анна"

# 4. Повторный запуск на тех же данных -> 0 новых строк (идемпотентность)
plan2 = index.plan_sync(existing_bank + plan["new_bank_rows"], existing_clients + plan["new_client_rows"], extracted)
assert plan2["new_bank_rows"] == []
assert plan2["new_client_rows"] == []

print("OK")
