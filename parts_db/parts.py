"""把 BOM Excel 匯入 SQLite，查詢「這個零件用在哪些設備」。

只在本機執行，不連網，也不經過 AI。用法見 README.md。
"""

import argparse
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "parts.db"

OVERVIEW_SHEETS = {"總覽"}            # 內容不完整，只拿來比對，不匯入
CATEGORY_SHEETS = {"它類", "噴嘴"}    # 是零件類別，不是設備
COLUMNS = {"品號": "part_no", "品名": "name", "規格": "spec", "廠商": "vendor",
           "備註": "note", "單價": "price", "數量": "quantity"}
REQUIRED = {"品號", "品名"}
HEADER_SEARCH_ROWS = 10
MAX_RESULTS = 30

SCHEMA = [
    "DROP TABLE IF EXISTS usages",
    "DROP TABLE IF EXISTS parts",
    "DROP TABLE IF EXISTS sheets",
    "DROP TABLE IF EXISTS import_info",
    """CREATE TABLE import_info (source_file TEXT NOT NULL, imported_at TEXT NOT NULL)""",
    """CREATE TABLE sheets (
        id INTEGER PRIMARY KEY,            -- 依 Excel 分頁順序
        name TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK (kind IN ('設備', '類別')))""",
    # 品號不是唯一鍵：同一品號可能是不同產品，所以用「品號＋品名」區分
    """CREATE TABLE parts (
        id INTEGER PRIMARY KEY,
        part_no TEXT NOT NULL,
        name TEXT NOT NULL,
        no_key TEXT NOT NULL,
        name_key TEXT NOT NULL,
        search_key TEXT NOT NULL,          -- 品號、品名、所有規格
        UNIQUE (no_key, name_key))""",
    # 每一列用料各存一筆，單價保留來源分頁
    """CREATE TABLE usages (
        part_id INTEGER NOT NULL REFERENCES parts (id),
        sheet_id INTEGER NOT NULL REFERENCES sheets (id),
        excel_row INTEGER NOT NULL,
        spec TEXT NOT NULL,
        vendor TEXT NOT NULL,
        note TEXT NOT NULL,
        price REAL,                        -- 沒有單價時為 NULL
        quantity TEXT NOT NULL,            -- 照原文保存，例如「1組」
        PRIMARY KEY (sheet_id, excel_row))""",
    "CREATE INDEX idx_usages_part ON usages (part_id)",
]


class BomError(Exception):
    """可以直接顯示給使用者的錯誤。"""


# ---------- 文字整理 ----------

def clean(value):
    """儲存格轉文字：換行和連續空白合併；0 在這份 BOM 代表空白。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = " ".join(str(value).split())
    return "" if text == "0" else text


def key(text):
    """比對用：不分全半形、大小寫和空白。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def parse_number(value):
    """回傳數字；不是有效數字時回傳 None。"""
    try:
        number = float(unicodedata.normalize("NFKC", str(value)).replace(",", ""))
    except ValueError:
        return None
    return number if 0 <= number < float("inf") else None


def show_number(number):
    return f"{number:,.2f}".rstrip("0").rstrip(".")


# ---------- 匯入 ----------

def find_header(rows):
    """回傳 (表頭列號, {欄位: 欄位位置})；找不到時回傳 None。"""
    for line, cells in enumerate(rows[:HEADER_SEARCH_ROWS], 1):
        found = {}
        for i, cell in enumerate(cells):
            title = key(clean(cell))
            if title in COLUMNS and title not in found:
                found[title] = i
        if REQUIRED <= found.keys():
            return line, found
    return None


def read_sheet(name, rows, formulas, warnings):
    """讀一個分頁，回傳用料列；問題寫進 warnings。"""
    header = find_header(rows)
    if header is None:
        raise BomError(f"分頁「{name}」找不到「品號」「品名」表頭，資料庫沒有更新。"
                       f"如果這個分頁不是用料表，請加上 --skip {name}")
    header_line, columns = header
    missing = [c for c in COLUMNS if c not in columns]
    if missing:
        warnings.append(f"{name}：沒有「{'、'.join(missing)}」欄，匯入後為空白")

    result = []
    for line, cells in enumerate(rows[header_line:], header_line + 1):
        where = f"{name} 第 {line} 列"
        raw = {field: cells[columns[title]] if title in columns else None
               for title, field in COLUMNS.items()}
        for title, i in columns.items():
            formula = formulas[line - 1][i]
            formula = getattr(formula, "text", formula)      # 陣列公式
            if cells[i] is None and isinstance(formula, str) and formula.startswith("="):
                warnings.append(f"{where}：「{title}」是公式但沒有儲存結果，"
                                "請用 Excel 開啟並存檔後重新匯入")
        item = {f: clean(raw[f]) for f in ("part_no", "name", "spec", "vendor", "note")}
        if not item["part_no"] and not item["name"]:
            if item["spec"]:
                warnings.append(f"{where}：沒有品號和品名，未匯入")
            continue
        if not item["part_no"]:
            if key(item["name"]) in {"合計", "小計", "總計"}:
                continue
            warnings.append(f"{where}：「{item['name']}」沒有品號")

        item["price"] = None
        if clean(raw["price"]):
            item["price"] = parse_number(raw["price"]) or None
            if item["price"] is None:
                warnings.append(f"{where}：單價「{clean(raw['price'])}」不是有效數字，已留空")

        quantity = "" if raw["quantity"] is None else str(raw["quantity"]).strip()
        number = parse_number(quantity) if quantity else None
        if not quantity:
            warnings.append(f"{where}：數量空白")
        elif number is None:
            quantity = clean(quantity)
            warnings.append(f"{where}：數量「{quantity}」不是純數字，照原文保存")
        else:
            quantity = f"{number:.10g}"
            if number == 0:
                warnings.append(f"{where}：數量是 0，請確認這台設備是否真的有用到")
        item.update(quantity=quantity, sheet=name, excel_row=line)
        result.append(item)
    return result


def read_bom(path, skip=()):
    """讀取 Excel，回傳 (要匯入的分頁名稱, 用料列, 提醒)。"""
    try:
        values = load_workbook(path, data_only=True)
        formulas = load_workbook(path)
    except FileNotFoundError:
        raise BomError(f"找不到檔案：{path}") from None
    except Exception as e:
        raise BomError(f"無法開啟 {path}，請確認是 .xlsx 檔且沒有加密（{e}）") from e

    skip = {key(s) for s in skip}
    names, items, warnings, overview = [], [], [], []
    for ws in values.worksheets:
        name = ws.title.strip()
        if key(name) in skip:
            continue
        rows = list(ws.iter_rows(values_only=True))
        if not any(cell is not None for cells in rows for cell in cells):
            warnings.append(f"{name}：空白分頁，已略過")
            continue
        formula_rows = list(formulas[ws.title].iter_rows(values_only=True))
        if name in OVERVIEW_SHEETS:
            overview += read_sheet(name, rows, formula_rows, [])
            continue
        if name in names:
            raise BomError(f"有兩個分頁都叫「{name}」（只差空白），請先改名。資料庫沒有更新。")
        names.append(name)
        items += read_sheet(name, rows, formula_rows, warnings)

    if not items:
        raise BomError("檔案裡沒有任何零件，資料庫沒有更新。")
    known = {key(i["part_no"]) for i in items}
    only = sorted({i["part_no"] for i in overview
                   if i["part_no"] and key(i["part_no"]) not in known})
    if only:
        warnings.append(f"總覽有 {len(only)} 個品號不在任何分頁，未匯入：{'、'.join(only)}")
    return names, items, warnings


def group_parts(items, warnings):
    """依「品號＋品名」分組，並列出同品號的品名或單價差異。"""
    by_number = {}
    for item in items:
        # 沒有品號的列，不同品名之間沒有關係，各自成一組
        number = key(item["part_no"]) or ("無品號", key(item["name"]))
        by_number.setdefault(number, {}).setdefault(key(item["name"]), []).append(item)

    groups = []
    for names in by_number.values():
        if "" in names and len(names) == 2:      # 漏填品名，但該品號只有一種品名
            blank = names.pop("")
            next(iter(names.values())).extend(blank)
        for rows in names.values():
            groups.append(rows)
            prices = sorted({r["price"] for r in rows if r["price"] is not None})
            if len(prices) > 1 and rows[0]["part_no"]:
                warnings.append(f"{rows[0]['part_no']}：同一零件有 {len(prices)} 種單價"
                                f"（{'、'.join(map(show_number, prices))}），全部保留")
        if len(names) > 1:
            first = next(iter(names.values()))[0]
            shown = "、".join(rows[0]["name"] or "（空白）" for rows in names.values())
            warnings.append(f"{first['part_no']}：同一品號有 {len(names)} 種品名（{shown}），分開顯示")
    return groups


def import_bom(path, db_path=DEFAULT_DB, skip=()):
    """整批取代資料庫內容；任何錯誤都會保留原本的資料。"""
    path, db_path = Path(path), Path(db_path)
    names, items, warnings = read_bom(path, skip)
    groups = group_parts(items, warnings)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path, timeout=30, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in SCHEMA:
                conn.execute(statement)
            conn.execute("INSERT INTO import_info VALUES (?, ?)",
                         (path.name, datetime.now().strftime("%Y-%m-%d %H:%M")))
            sheet_ids = {}
            for i, name in enumerate(names, 1):
                kind = "類別" if name in CATEGORY_SHEETS else "設備"
                conn.execute("INSERT INTO sheets VALUES (?, ?, ?)", (i, name, kind))
                sheet_ids[name] = i
            for i, rows in enumerate(groups, 1):
                part_no, name = rows[0]["part_no"], rows[0]["name"]
                search = "\n".join(dict.fromkeys(
                    key(t) for t in (part_no, name, *(r["spec"] for r in rows)) if t))
                conn.execute("INSERT INTO parts VALUES (?, ?, ?, ?, ?, ?)",
                             (i, part_no, name, key(part_no), key(name), search))
                conn.executemany(
                    "INSERT INTO usages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(i, sheet_ids[r["sheet"]], r["excel_row"], r["spec"], r["vendor"],
                      r["note"], r["price"], r["quantity"]) for r in rows])
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return {"rows": len(items), "parts": len(groups), "warnings": warnings,
            "machines": [n for n in names if n not in CATEGORY_SHEETS],
            "categories": [n for n in names if n in CATEGORY_SHEETS]}


# ---------- 查詢 ----------

def open_readonly(db_path):
    db_path = Path(db_path).resolve()
    if not db_path.is_file():
        raise BomError("還沒有匯入資料，請先執行 python parts.py import 檔案.xlsx")
    conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def find_parts(db_path, query):
    """用品號、品名或規格找零件。品號完全相同時只回傳該品號。"""
    terms = [key(t) for t in query.split()]
    if not terms:
        return []
    with open_readonly(db_path) as conn:
        found = conn.execute("SELECT * FROM parts WHERE no_key = ? ORDER BY id",
                             (key(query),)).fetchall()
        if not found:
            where = " AND ".join(["instr(search_key, ?) > 0"] * len(terms))
            found = conn.execute(f"SELECT * FROM parts WHERE {where} ORDER BY no_key, id",
                                 terms).fetchall()
        return [_describe(conn, part) for part in found]


def _describe(conn, part):
    usages = [dict(u) for u in conn.execute("""
        SELECT s.name AS sheet, s.kind, u.excel_row, u.spec, u.vendor, u.note,
               u.price, u.quantity
        FROM usages u JOIN sheets s ON s.id = u.sheet_id
        WHERE u.part_id = ? ORDER BY s.id, u.excel_row""", (part["id"],))]
    prices = {}
    for u in usages:
        if u["price"] is not None:
            sheets = prices.setdefault((u["price"], u["vendor"]), [])
            if u["sheet"] not in sheets:
                sheets.append(u["sheet"])

    def sheets_of(kind):
        return list(dict.fromkeys(u["sheet"] for u in usages if u["kind"] == kind))

    return {"part_no": part["part_no"], "name": part["name"], "usages": usages,
            "machines": sheets_of("設備"), "categories": sheets_of("類別"),
            "prices": [{"price": p, "vendor": v, "sheets": s}
                       for (p, v), s in prices.items()]}


def sheet_parts(db_path, name):
    """列出一台設備（或一個類別）的所有零件；沒有這個名稱時回傳 None。"""
    with open_readonly(db_path) as conn:
        sheets = conn.execute("SELECT * FROM sheets ORDER BY id").fetchall()
        match = ([s for s in sheets if s["name"] == name.strip()]
                 or [s for s in sheets if key(s["name"]) == key(name)])
        if not match:
            return None
        rows = conn.execute("""
            SELECT p.part_no, p.name, u.spec, u.quantity, u.excel_row
            FROM usages u JOIN parts p ON p.id = u.part_id
            WHERE u.sheet_id = ? ORDER BY u.excel_row""", (match[0]["id"],)).fetchall()
        return {"name": match[0]["name"], "kind": match[0]["kind"],
                "rows": [dict(r) for r in rows]}


# ---------- 顯示 ----------

def format_part(part):
    lines = [f"■ {part['part_no'] or '（無品號）'}　{part['name'] or '（無品名）'}"]
    specs = list(dict.fromkeys(u["spec"] for u in part["usages"] if u["spec"]))
    if specs:
        lines.append(f"  規格：{'／'.join(specs)}")

    def with_quantity(sheet):
        amounts = [u["quantity"] or "未填" for u in part["usages"] if u["sheet"] == sheet]
        rows = f"，共 {len(amounts)} 列" if len(amounts) > 1 else ""
        return f"{sheet}（數量 {'、'.join(amounts)}{rows}）"

    if part["machines"]:
        lines.append(f"  用於設備：{'、'.join(map(with_quantity, part['machines']))}")
    else:
        lines.append("  用於設備：BOM 裡沒有對應的設備")
    if part["categories"]:
        lines.append(f"  也列在類別：{'、'.join(map(with_quantity, part['categories']))}")
    for p in part["prices"]:
        lines.append(f"  單價：{show_number(p['price'])}（廠商 {p['vendor'] or '未填'}；"
                     f"來自 {'、'.join(p['sheets'])}）")
    if not part["prices"]:
        lines.append("  單價：無資料")
    notes = list(dict.fromkeys(u["note"] for u in part["usages"] if u["note"]))
    if notes:
        lines.append(f"  備註：{'／'.join(notes)}")
    return "\n".join(lines)


def print_source(db_path):
    with open_readonly(db_path) as conn:
        info = conn.execute("SELECT * FROM import_info").fetchone()
    print(f"資料來源：{info['source_file']}（{info['imported_at']} 匯入）\n")


def print_parts(db_path, query):
    found = find_parts(db_path, query)
    if not found:
        print(f"找不到「{query}」。")
        return False
    numbers = {}
    for p in found:
        if p["part_no"]:
            numbers[p["part_no"]] = numbers.get(p["part_no"], 0) + 1
    for number, count in numbers.items():
        if count > 1:
            print(f"⚠ {number}：同一品號有 {count} 種品名，可能是不同零件，請核對。")
    for p in found[:MAX_RESULTS]:
        print(format_part(p))
    if len(found) > MAX_RESULTS:
        print(f"共 {len(found)} 項，只顯示前 {MAX_RESULTS} 項，請輸入更完整的字詞。")
    return True


def print_sheet(sheet):
    label = "" if sheet["kind"] == "設備" else "（這是類別，不是設備）"
    print(f"{sheet['name']} 的零件{label}，共 {len(sheet['rows'])} 列：")
    for r in sheet["rows"]:
        spec = f"　{r['spec']}" if r["spec"] else ""
        print(f"  {r['part_no'] or '（無品號）'}　{r['name'] or '（無品名）'}{spec}"
              f"　數量 {r['quantity'] or '未填'}")


def run_import(args):
    report = import_bom(args.excel, args.db, args.skip)
    print(f"匯入完成：{report['rows']} 列用料，{report['parts']} 種零件")
    print(f"設備：{'、'.join(report['machines'])}")
    if report["categories"]:
        print(f"類別（不算設備）：{'、'.join(report['categories'])}")
    report_path = Path(args.db).parent / "匯入報告.txt"
    report_path.write_text("\n".join(report["warnings"] or ["沒有需要核對的項目"]) + "\n",
                           encoding="utf-8-sig")
    if report["warnings"]:
        print(f"\n有 {len(report['warnings'])} 項需要核對，完整清單在 {report_path}")
        for w in report["warnings"][:10]:
            print(" -", w)
    return 0


def run_prompt(db_path):
    print_source(db_path)
    print("輸入品號、品名或規格，查用在哪些設備；輸入設備名稱，列出它的零件。直接按 Enter 結束。")
    while True:
        try:
            query = input("\n查詢：").strip()
        except EOFError:
            return 0
        if not query:
            return 0
        sheet = sheet_parts(db_path, query)
        if sheet:
            print_sheet(sheet)
        else:
            print_parts(db_path, query)


def main(argv=None):
    parser = argparse.ArgumentParser(description="零件與設備查詢（不加指令會進入查詢畫面）")
    parser.add_argument("--db", default=DEFAULT_DB, help="資料庫位置")
    commands = parser.add_subparsers(dest="command")
    p = commands.add_parser("import", help="匯入 BOM Excel，取代現有資料")
    p.add_argument("excel")
    p.add_argument("--skip", action="append", default=[], help="不匯入的分頁，可重複使用")
    p = commands.add_parser("find", help="查零件用在哪些設備")
    p.add_argument("query", nargs="+")
    p = commands.add_parser("machine", help="列出一台設備的零件")
    p.add_argument("name", nargs="+")
    args = parser.parse_args(argv)

    try:
        if args.command == "import":
            return run_import(args)
        if args.command == "find":
            print_source(args.db)
            return 0 if print_parts(args.db, " ".join(args.query)) else 1
        if args.command == "machine":
            print_source(args.db)
            sheet = sheet_parts(args.db, " ".join(args.name))
            if sheet is None:
                print(f"沒有「{' '.join(args.name)}」這個設備或類別。")
                return 1
            print_sheet(sheet)
            return 0
        return run_prompt(args.db)
    except BomError as e:
        print(f"錯誤：{e}")
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")      # 舊版 Windows 編碼印不出的字不要中斷程式
    sys.exit(main())
