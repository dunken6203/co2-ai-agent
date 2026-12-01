
from pathlib import Path
from datetime import datetime, date
import sqlite3
from openpyxl import load_workbook, Workbook

SOURCE = Path("staff_excel")
OUTPUT = Path("output")
DB_DIR = Path("database")

OUTPUT.mkdir(exist_ok=True)
DB_DIR.mkdir(exist_ok=True)

HEADERS = [
    "訂單編號", "日期", "客戶名稱",
    "產品", "數量kg", "單價"
]

records = []
seen = set()

# 1. 讀取所有員工 Excel
files = sorted(SOURCE.glob("sales_*.xlsx"))

if not files:
    raise RuntimeError("找不到員工 Excel，請先建立範例")

for file in files:
    employee = file.stem.replace("sales_", "")

    wb = load_workbook(file, read_only=True, data_only=True)

    try:
        if "銷售資料" not in wb.sheetnames:
            raise ValueError(f"{file.name} 缺少銷售資料工作表")

        ws = wb["銷售資料"]
        rows = ws.iter_rows(values_only=True)
        headers = list(next(rows, []))

        if headers != HEADERS:
            raise ValueError(f"{file.name} 欄位格式不正確")

        for line, row in enumerate(rows, start=2):
            if not any(v is not None for v in row):
                continue

            if len(row) != 6 or any(
                v is None or str(v).strip() == ""
                for v in row
            ):
                raise ValueError(
                    f"{file.name} 第 {line} 列資料不完整"
                )

            order_id, day, customer, product, qty, price = row

            if isinstance(day, (datetime, date)):
                day = day.strftime("%Y-%m-%d")
            else:
                day = date.fromisoformat(str(day)).isoformat()

            qty = float(qty)
            price = float(price)

            if qty <= 0 or price < 0:
                raise ValueError(
                    f"{file.name} 第 {line} 列數量或單價異常"
                )

            order_id = str(order_id).strip()
            key = (employee, order_id)

            if key in seen:
                raise ValueError(f"重複訂單：{key}")

            seen.add(key)

            records.append((
                employee, order_id, day,
                str(customer).strip(),
                str(product).strip(),
                qty, price
            ))
    finally:
        wb.close()

# 2. 建立資料庫並寫入
db_path = DB_DIR / "co2.db"

with sqlite3.connect(db_path) as conn:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sales (
            employee TEXT NOT NULL,
            order_id TEXT NOT NULL,
            sale_date TEXT NOT NULL,
            customer TEXT NOT NULL,
            product TEXT NOT NULL,
            quantity REAL NOT NULL,
            unit_price REAL NOT NULL,
            PRIMARY KEY (employee, order_id)
        )
    """)

    conn.executemany("""
        INSERT INTO sales
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(employee, order_id)
        DO UPDATE SET
            sale_date = excluded.sale_date,
            customer = excluded.customer,
            product = excluded.product,
            quantity = excluded.quantity,
            unit_price = excluded.unit_price
    """, records)

# 3. 輸出整合 Excel
wb = Workbook()
ws = wb.active
ws.title = "整合銷售資料"

ws.append([
    "業務人員", *HEADERS, "金額"
])

for employee, order_id, day, customer, product, qty, price in records:
    ws.append([
        employee, order_id, day,
        customer, product, qty, price,
        round(qty * price, 2)
    ])

output_path = OUTPUT / "master_sales.xlsx"
wb.save(output_path)

print(f"讀取檔案：{len(files)} 份")
print(f"本次來源資料：{len(records)} 筆")
print(f"資料庫：{db_path}")
print(f"整合 Excel：{output_path}")
print("同步完成！")
