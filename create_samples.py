
from pathlib import Path
from openpyxl import Workbook

folder = Path("staff_excel")
folder.mkdir(exist_ok=True)

samples = {
    "A": [
        ["A001", "2026-11-01", "甲電子", "液態CO2", 2000, 18],
        ["A002", "2026-11-03", "乙食品", "乾冰", 500, 45],
    ],
    "B": [
        ["B001", "2026-11-02", "丙科技", "液態CO2", 3000, 20],
        ["B002", "2026-11-05", "丁金屬", "液態CO2", 1500, 19],
    ],
    "C": [
        ["C001", "2026-11-04", "戊精密", "乾冰", 300, 60],
        ["C002", "2026-11-06", "己化工", "液態CO2", 4000, 17],
    ],
}

headers = [
    "訂單編號", "日期", "客戶名稱",
    "產品", "數量kg", "單價"
]

for employee, rows in samples.items():
    wb = Workbook()
    ws = wb.active
    ws.title = "銷售資料"

    ws.append(headers)

    for row in rows:
        ws.append(row)

    path = folder / f"sales_{employee}.xlsx"
    wb.save(path)
    print(f"已建立：{path}")

print("三份模擬 Excel 建立完成")
