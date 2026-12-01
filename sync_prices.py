"""把 price_excel/乾冰CO2單價.xlsx 的「價格歷史」「客戶主檔」同步到 database/co2.db。

Excel 是唯一的資料來源：每次同步都會整批取代資料庫裡的價格資料。
業務修改 Excel 並存檔後，執行：python sync_prices.py
"""

import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

BASE_DIR = Path(__file__).resolve().parent
PRICE_DIR = BASE_DIR / "price_excel"
EXCEL_PATH = PRICE_DIR / "乾冰CO2單價.xlsx"          # 主要價格表（必須存在）
NOT_PRICE_FILES = {"槽車客戶對照.xlsx"}               # 同資料夾但不是價格表



DB_TIMEOUT = 60      # 資料庫正忙時最多等幾秒


def run_script(conn, sql):
    """逐句執行 SQL（不用 executescript，才能和後面的寫入放在同一個交易裡）。"""
    for stmt in sql.split(";"):
        if stmt.strip():
            conn.execute(stmt)

def price_files():
    """price_excel 資料夾內所有價格表：乾冰CO2單價.xlsx、其他氣體單價.xlsx…"""
    files = [p for p in sorted(PRICE_DIR.glob("*.xlsx"))
             if not p.name.startswith("~$") and p.name not in NOT_PRICE_FILES]
    return sorted(files, key=lambda p: p != EXCEL_PATH)   # 主要價格表排第一
DB_PATH = BASE_DIR / "database" / "co2.db"

HISTORY_HEADERS = [
    "產品類別", "客戶", "品項規格", "生效日期", "單價", "單位",
    "狀態", "需人工確認", "原始內容", "說明", "原表位置",
]
CUSTOMER_HEADERS = [
    "產品類別", "客戶", "付款條件(原文)", "分級", "客供商編號", "維護業務",
]
CATEGORIES = {"液態CO2(槽車)", "CO2鋼瓶(工業)", "CO2鋼瓶(食品級)", "乾冰",
              "氧氣", "氮氣", "液態氮", "氬氣", "混合氣", "乙炔"}
STATUSES = {"有效", "未報價", "需重新報價", "X(不供應/停報)", "沿用前價", "待確認", "結束營業"}


def text(v):
    return "" if v is None else str(v).strip()


def to_iso(v, where, errors):
    if v is None or text(v) == "":
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    try:
        return date.fromisoformat(text(v)).isoformat()
    except ValueError:
        errors.append(f"{where}：日期格式錯誤「{v}」，請用 2026-12-01 這種格式")
        return None


def read_sheet(wb, name, headers):
    if name not in wb.sheetnames:
        raise SystemExit(f"Excel 缺少「{name}」工作表")
    ws = wb[name]
    rows = ws.iter_rows(values_only=True)
    head = [text(h) for h in next(rows, [])][: len(headers)]
    if head != headers:
        raise SystemExit(f"「{name}」欄位標題不符，應為：{headers}\n實際為：{head}")
    for line, row in enumerate(rows, start=2):
        row = list(row[: len(headers)]) + [None] * (len(headers) - len(row))
        if all(text(v) == "" for v in row):
            continue
        yield line, row


def main():
    if not EXCEL_PATH.is_file():
        raise SystemExit(f"找不到價格表：{EXCEL_PATH}")

    errors, warnings = [], []
    customers, history = [], []
    for path in price_files():
        read_price_file(path, customers, history, errors, warnings)
    print("讀取價格表：" + "、".join(p.name for p in price_files()))
    finish(customers, history, errors, warnings)


def read_price_file(path, customers, history, errors, warnings):
    # data_only=True：只讀數值，不需要公式
    wb = load_workbook(path, read_only=True, data_only=True)
    tag = "" if path == EXCEL_PATH else f"[{path.name}] "
    try:
        cust_names = set()
        for line, r in read_sheet(wb, "客戶主檔", CUSTOMER_HEADERS):
            cat, name = text(r[0]), text(r[1])
            where = f"{tag}客戶主檔 第{line}列"
            if not name:
                errors.append(f"{where}：客戶名稱空白")
                continue
            if cat not in CATEGORIES:
                errors.append(f"{where}：產品類別「{cat}」不在清單內")
            cust_names.add(name)
            customers.append((cat, name, *[text(v) for v in r[2:6]]))

        for line, r in read_sheet(wb, "價格歷史", HISTORY_HEADERS):
            where = f"{tag}價格歷史 第{line}列"
            cat, cust, item = text(r[0]), text(r[1]), text(r[2])
            status = text(r[6]) or "有效"
            if not cust or not item:
                errors.append(f"{where}：客戶或品項規格空白")
                continue
            if cat not in CATEGORIES:
                errors.append(f"{where}：產品類別「{cat}」不在清單內")
            if status not in STATUSES:
                errors.append(f"{where}：狀態「{status}」不在清單內")
            if cust not in cust_names:
                warnings.append(f"{where}：客戶「{cust}」不在客戶主檔")

            price = r[4]
            if price is not None and text(price) != "":
                try:
                    price = float(price)
                    if price < 0:
                        raise ValueError
                except ValueError:
                    errors.append(f"{where}：單價「{r[4]}」不是有效數字")
                    continue
            else:
                price = None
            if status == "有效" and price is None:
                errors.append(f"{where}：狀態是「有效」但沒有填單價")

            history.append((
                cat, cust, item, to_iso(r[3], where, errors), price,
                text(r[5]), status, text(r[7]) == "是",
                text(r[8]), text(r[9]), text(r[10]), line,
            ))
    finally:
        wb.close()


def finish(customers, history, errors, warnings):
    for w in warnings[:20]:
        print("提醒：", w)
    if errors:
        print(f"\n發現 {len(errors)} 個錯誤，資料庫未更新：")
        for e in errors[:50]:
            print(" -", e)
        sys.exit(1)

    DB_PATH.parent.mkdir(exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=DB_TIMEOUT) as conn:
        conn.execute("BEGIN IMMEDIATE")      # 整批替換：查詢不會讀到寫一半的資料
        run_script(conn, """
            DROP TABLE IF EXISTS price_history;
            DROP TABLE IF EXISTS price_customers;
            CREATE TABLE price_customers (
                category TEXT NOT NULL,
                customer TEXT NOT NULL,
                payment_terms TEXT,
                grade TEXT,
                vendor_code TEXT,
                sales_rep TEXT
            );
            CREATE TABLE price_history (
                category TEXT NOT NULL,
                customer TEXT NOT NULL,
                item TEXT NOT NULL,
                effective_date TEXT,          -- YYYY-MM-DD，可為空（原表的原價欄）
                unit_price REAL,              -- 只有狀態為「有效」時才有值
                unit TEXT,
                status TEXT NOT NULL,
                needs_review INTEGER NOT NULL,
                raw_text TEXT,
                note TEXT,
                source_cell TEXT,
                excel_row INTEGER
            );
            CREATE INDEX idx_price_key
                ON price_history (customer, category, item, effective_date);
        """)
        conn.executemany(
            "INSERT INTO price_customers VALUES (?, ?, ?, ?, ?, ?)", customers)
        conn.executemany(
            "INSERT INTO price_history VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            history)

    print(f"客戶主檔：{len(customers)} 筆")
    print(f"價格歷史：{len(history)} 筆")
    print(f"提醒：{len(warnings)} 筆")
    print(f"資料庫：{DB_PATH}")
    print("價格同步完成！")


if __name__ == "__main__":
    main()
