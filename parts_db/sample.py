"""產生虛構的 BOM，用來試用和測試。品號、廠商、單價、設備名稱都不是真的。"""

import sys
from pathlib import Path

from openpyxl import Workbook

HEAD = ["品號", "品名", "規格", "廠商", "備註", "單價", "數量"]
SHEETS = {
    "T1": [
        ["DEMO-001", "減速馬達", "220V 60Hz", "範例甲商", 0, 2000, 1],
        ["DEMO-002", "O 型環", "P-20", "範例乙商", 0, 0, 4],
        ["DEMO-003", "噴嘴\n圓形", 0, "範例甲商", 0, 500, 1],
        ["DEMO-004", "快拆接頭", '1/2"', "範例乙商", "附墊片", None, "1組"],
    ],
    "T1+": [
        ["DEMO-001", "減速馬達", "220V 60Hz", "範例甲商", 0, 2200, 1],
        ["DEMO-002", "O 型環", "P-20", "範例乙商", 0, None, 2],
        ["DEMO-002", "O 型環", "P-20", "範例乙商", "備品", None, 2],
    ],
    "Tm 15": [
        ["DEMO-001", "減速馬達", "220V 60Hz", "範例甲商", 0, 2000, 1],
        ["DEMO-005", "壓力表", "0-10 bar", "範例丙商", 0, 350, None],
    ],
    "它類": [["DEMO-006", "警示貼紙", 0, 0, 0, 15, 1]],
    "噴嘴": [["DEMO-003", "扁平噴嘴", "寬 40 mm", "範例丙商", 0, 900, 1]],
}


def build(path):
    wb = Workbook()
    overview = wb.active
    overview.title = "總覽"
    overview.append(["虛構範例"])
    overview.merge_cells("A1:G1")
    overview.append(HEAD)
    for r in SHEETS["T1"]:
        overview.append(r)
    for name, rows in SHEETS.items():
        ws = wb.create_sheet(name)
        ws.append(HEAD + [12345])            # 有些分頁的小計欄，表頭是總金額
        for r in rows:
            ws.append(r)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        Path(__file__).resolve().parent / "data" / "範例BOM（虛構）.xlsx")
    build(target)
    print(f"已產生 {target}")
