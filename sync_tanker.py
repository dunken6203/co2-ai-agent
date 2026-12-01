"""把槽車日報表（每月一張「115 10月槽車日報表」）的客戶出貨量，以及「每月拉料噸數」
（114 年以後的格式）的供應商拉料量，同步到 database/co2.db。

用法：
  python sync_tanker.py                    匯入 tanker_excel 資料夾內所有日報表
  python sync_tanker.py 檔案1.xlsx ...      手動指定要匯入的檔案
  python sync_tanker.py --suggest          把對照表還沒有的客戶名稱加進「槽車客戶對照.xlsx」（附系統建議）

資料夾可用環境變數 TANKER_EXCEL_DIR 指定（NAS 的 Docker 會設成掛載進來的資料夾），子資料夾也會讀取。
日報表只讀不寫。每次同步都整批取代資料庫內的槽車出貨資料；有錯誤時資料庫不會被更新。
"""

import re
import sqlite3
import sys
import os
import warnings
from datetime import date
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.worksheet.datavalidation import DataValidation

warnings.filterwarnings("ignore", category=UserWarning)   # 日報表內的圖表讀不到不影響數字

BASE_DIR = Path(__file__).resolve().parent
TANKER_DIR = Path(os.getenv("TANKER_EXCEL_DIR", BASE_DIR / "tanker_excel"))
MAP_PATH = BASE_DIR / "price_excel" / "槽車客戶對照.xlsx"
DB_PATH = BASE_DIR / "database" / "co2.db"

SHEET_RE = re.compile(r"(\d{2,3})\s*(\d{1,2})\s*月\s*槽車日報表")
MAP_HEADERS = ["日報表名稱", "價格表客戶", "類別", "計入銷量", "確認", "建議依據", "地點"]



DB_TIMEOUT = 60      # 資料庫正忙時最多等幾秒


def run_script(conn, sql):
    """逐句執行 SQL（不用 executescript，才能和後面的寫入放在同一個交易裡）。"""
    for stmt in sql.split(";"):
        if stmt.strip():
            conn.execute(stmt)

def text(v):
    return "" if v is None else str(v).strip()


# ---------------- 讀日報表 ----------------

def tanker_files(args):
    if args:
        return [Path(a) for a in args]
    if not TANKER_DIR.is_dir():
        raise SystemExit(f"找不到日報表資料夾：{TANKER_DIR}")
    # 由新到舊：同一個月份出現在多個檔案時，採用最後修改的檔案
    return sorted((p for p in TANKER_DIR.rglob("*.xlsx") if not p.name.startswith("~$")),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def read_reports(files, errors, warns, with_food=False, pickups=None):
    """回傳 (出貨紀錄 list, {日報表名稱: {region, food}})。pickups 傳入 list 時一併讀拉料。"""
    records, names, seen_month = [], {}, {}
    seen_pick = set()
    for path in files:
        try:
            wb = load_workbook(path, data_only=True)
        except Exception as exc:
            warns.append(f"{path.name}：無法開啟（{type(exc).__name__}），已略過")
            continue
        wf = load_workbook(path) if with_food else None
        matched = 0
        for idx, ws in enumerate(wb.worksheets):
            m = SHEET_RE.search(ws.title)
            if not m:
                continue
            matched += 1
            roc_y, mon = int(m.group(1)), int(m.group(2))
            m1 = re.search(r"(\d{2,3})\s*年\s*(\d{1,2})\s*月", text(ws["D1"].value))
            if m1 and (int(m1.group(1)), int(m1.group(2))) != (roc_y, mon):
                warns.append(f"{path.name}「{ws.title.strip()}」：工作表名稱是 {roc_y}年{mon}月，"
                             f"表內 D1 是 {m1.group(1)}年{m1.group(2)}月，以 D1 為準")
                roc_y, mon = int(m1.group(1)), int(m1.group(2))
            year = roc_y + 1911
            tag = f"{path.name}「{ws.title.strip()}」"
            if (year, mon) in seen_month:
                prev = seen_month[(year, mon)]
                if prev.startswith(path.name + "「"):
                    warns.append(f"{tag}：{roc_y}年{mon}月 在同一個檔案出現兩次，只採用 {prev}")
                else:
                    warns.append(f"{tag}：{roc_y}年{mon}月 已採用較新的 {prev}，這張略過")
                continue
            seen_month[(year, mon)] = tag

            # 第 1 列：日期欄（1~31）與「合計」欄
            day_cols, total_col = {}, None
            for c in range(1, ws.max_column + 1):
                v = ws.cell(1, c).value
                if text(v) == "合計":
                    total_col = c
                elif isinstance(v, (int, float)) or text(v).isdigit():
                    d = int(float(v))
                    if 1 <= d <= 31 and d not in day_cols.values():
                        day_cols[c] = d
            end = next((r for r in range(3, min(ws.max_row, 300) + 1)
                        if text(ws.cell(r, 4).value).startswith("合計(A)")), None)
            if not day_cols or end is None:
                warns.append(f"{tag}：找不到日期列或「合計(A)」列，格式和 115 年不同，這張略過")
                continue

            food_rows = set()
            if wf is not None:
                f = text(wf.worksheets[idx].cell(end + 1, total_col or 38).value)
                food_rows = {int(x) for x in re.findall(r"AL(\d+)", f)}

            for r in range(3, end):
                name = text(ws.cell(r, 5).value)
                if not name:
                    continue
                region = text(ws.cell(r, 4).value)
                info = names.setdefault(name, {"region": region, "food": False})
                info["region"] = info["region"] or region
                info["food"] = info["food"] or (r in food_rows)
                row_sum = 0.0
                for c, d in day_cols.items():
                    cell = ws.cell(r, c)
                    v = cell.value
                    if v is None or (isinstance(v, str) and not v.strip()):
                        continue
                    if not isinstance(v, (int, float)):
                        try:
                            v = float(str(v).replace(",", ""))
                        except ValueError:
                            warns.append(f"{tag} {cell.coordinate}（{name} {d}日）不是數字「{v}」，已略過")
                            continue
                    if v == 0:
                        continue
                    try:
                        day = date(year, mon, d)
                    except ValueError:
                        warns.append(f"{tag} {cell.coordinate}：{mon}月沒有 {d} 日，但填了 {v}，已略過")
                        continue
                    row_sum += v
                    records.append((day.isoformat(), year, mon, region, name, float(v),
                                    f"{ws.title.strip()}!{cell.coordinate}", path.name))
                if total_col:
                    t = ws.cell(r, total_col).value
                    if isinstance(t, (int, float)) and abs(t - row_sum) > 0.5:
                        warns.append(f"{tag} 第{r}列 {name}：每日加總 {row_sum:g} ≠ 合計欄 {t:g}")
        got_pick = 0
        if pickups is not None:
            for rec in read_pickups(path, wb, warns):
                key = (rec[1], rec[2])
                if key in seen_pick and (path.name, key) not in seen_pick:
                    continue          # 較新的檔案已有這個月的拉料
                seen_pick.add(key)
                seen_pick.add((path.name, key))
                pickups.append(rec)
                got_pick += 1
        if matched == 0 and not got_pick:
            warns.append(f"{path.name}：沒有日報表或 114 年格式的拉料工作表，已略過")
        wb.close()
    return records, names


# ---------------- 拉料（向供應商進貨，114 年以後的格式） ----------------

PICKUP_FROM_YEAR = 2025      # 民國 114 年
PICK_TITLE = re.compile(r"(\d{2,3})\s*年\s*/\s*(\d{1,2})\s*月")


def read_pickups(path, wb, warns):
    """讀 114 年以後「每月拉料噸數」格式：一個月一張，左右兩區（工業／食品），
    第 2 列供應商、第 4 列第幾車、日期在每區第一欄，最後有「車數」「總噸數」列。"""
    records = []
    seen = set()
    for ws in wb.worksheets:
        # 第 1 列找各區塊：「114年/1月」所在欄 = 日期欄
        blocks = []
        for c in range(1, ws.max_column + 1):
            m = PICK_TITLE.search(text(ws.cell(1, c).value))
            if m:
                blocks.append(c)
        if not blocks or "拉料" not in "".join(text(ws.cell(1, c).value) for c in range(1, ws.max_column + 1)):
            continue
        # 年份以檔名（-115）為準、月份以工作表名稱（6月）為準；表內 A1 常有複製時沒改到的年份
        m = PICK_TITLE.search(text(ws.cell(1, blocks[0]).value))
        roc_y, mon = int(m.group(1)), int(m.group(2))
        fy = re.search(r"(1\d{2})", path.stem)
        sm = re.match(r"\s*(\d{1,2})\s*月", ws.title)
        ny = int(fy.group(1)) if fy else roc_y
        nm = int(sm.group(1)) if sm else mon
        if ny + 1911 < PICKUP_FROM_YEAR:
            continue          # 只讀 114 年以後的拉料（舊格式不讀）
        if (ny, nm) != (roc_y, mon):
            warns.append(f"{path.name}「{ws.title.strip()}」：表內寫 {roc_y}年/{mon}月，"
                         f"依檔名與工作表名稱採用 {ny}年{nm}月")
        year, mon = ny + 1911, nm
        if year < PICKUP_FROM_YEAR:
            continue          # 只讀 114 年以後的拉料（舊格式不讀）
        tag = f"{path.name}「{ws.title.strip()}」"
        if (year, mon) in seen:
            warns.append(f"{tag}：拉料 {year - 1911}年{mon}月 重複，這張略過")
            continue
        seen.add((year, mon))

        for bi, date_col in enumerate(blocks):
            end_col = (blocks[bi + 1] - 1) if bi + 1 < len(blocks) else ws.max_column
            title = "".join(text(ws.cell(1, c).value) for c in range(date_col, end_col + 1))
            section = "食品" if "食品" in title else "工業"
            # 每一欄屬於哪個供應商（第 2 列，合併儲存格只有第一欄有字）
            suppliers, cur = {}, ""
            for c in range(date_col + 2, end_col + 1):
                name = text(ws.cell(2, c).value)
                if name:
                    cur = name
                if cur and text(ws.cell(4, c).value):
                    suppliers[c] = cur
            if not suppliers:
                continue
            totals_row = None
            sums = {}
            for r in range(5, ws.max_row + 1):
                label = text(ws.cell(r, date_col).value)
                if label.startswith("車數"):
                    continue
                if label.startswith("總噸數"):
                    totals_row = r
                    break
                if not label.isdigit():
                    continue
                d = int(label)
                for c, sup in suppliers.items():
                    v = ws.cell(r, c).value
                    if v is None or (isinstance(v, str) and not v.strip()):
                        continue
                    try:
                        v = float(str(v).replace(",", ""))
                    except ValueError:
                        warns.append(f"{tag} {ws.cell(r, c).coordinate}（{sup}）不是數字「{v}」，已略過")
                        continue
                    if v == 0:
                        continue
                    try:
                        day = date(year, mon, d)
                    except ValueError:
                        warns.append(f"{tag} {ws.cell(r, c).coordinate}：{mon}月沒有 {d} 日，已略過")
                        continue
                    sums[sup] = sums.get(sup, 0) + v
                    records.append((day.isoformat(), year, mon, section, sup,
                                    text(ws.cell(4, c).value), v,
                                    f"{ws.title.strip()}!{ws.cell(r, c).coordinate}", path.name))
            # 和「總噸數」列核對
            if totals_row:
                firsts = {}
                for c, sup in suppliers.items():
                    firsts.setdefault(sup, c)
                for sup, c in firsts.items():
                    t = ws.cell(totals_row, c).value
                    if isinstance(t, (int, float)) and abs(t - sums.get(sup, 0)) > 0.5:
                        warns.append(f"{tag} {section} {sup}：每日實際加總 {sums.get(sup, 0):g}，表上總噸數 {t:g}（總噸數可能是訂單結算數，僅供參考）")
    return records


# ---------------- 客戶對照表 ----------------

def read_map():
    if not MAP_PATH.is_file():
        return {}
    wb = load_workbook(MAP_PATH, data_only=True)
    ws = wb.active
    head = [text(c.value) for c in ws[1]][: len(MAP_HEADERS)]
    if head != MAP_HEADERS:
        raise SystemExit(f"「{MAP_PATH.name}」標題列不符，應為：{MAP_HEADERS}")
    out = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        name = text(row[0])
        if not name:
            continue
        out[name] = {
            "price_customer": text(row[1]),
            "category": text(row[2]) or "工業",
            "count": text(row[3]) != "否",
            "confirmed": text(row[4]) == "是",
        }
    wb.close()
    return out


CN = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
      "六": "6", "七": "7", "八": "8", "九": "9", "十": "10"}
NOISE = re.compile(r"^(\d+(\.\d+)?\s*T?|\d+T?/\d+T?|冷研|自載|自取|COA|C|新桶.*|出單不簽名.*)$", re.I)


def tokens(n):
    n = n.replace("（", "(").replace("）", ")").replace("＜", "<").replace("＞", ">")
    out = set()
    for p in re.split(r"[()<>\s]+", n):
        p = p.strip()
        if not p or NOISE.match(p):
            continue
        for k, v in CN.items():
            p = p.replace(k + "廠", v + "廠")
        out.add(p)
    return out


def suggest(name, price_customers):
    tn = tokens(name)
    best, why = "", ""
    score = 0.0
    for p in price_customers:
        tp = tokens(p)
        s = len(tn & tp) / max(1, len(tn | tp))
        reason = "名稱相同" if s == 1 else "部分名稱相同"
        if s == 0:
            if any((a in b or b in a) for a in tn for b in tp if len(a) >= 2 and len(b) >= 2):
                s, reason = 0.4, "名稱互相包含"
            elif any(sorted(a) == sorted(b) for a in tn for b in tp if len(a) >= 3):
                s, reason = 0.3, "字相同但順序不同"
        if s > score:
            score, best, why = s, p, reason
    return best, why, score >= 1.0


def write_suggestions(files):
    errors, warns = [], []
    _, names = read_reports(files, errors, warns, with_food=True)
    for e in errors:
        print("錯誤：", e)
    with sqlite3.connect(DB_PATH, timeout=DB_TIMEOUT) as conn:
        try:
            pcs = [r[0] for r in conn.execute(
                "SELECT DISTINCT customer FROM price_history WHERE category='液態CO2(槽車)'")]
        except sqlite3.OperationalError:
            raise SystemExit("資料庫還沒有價格資料，請先執行 python sync_prices.py")

    if MAP_PATH.is_file():
        wb = load_workbook(MAP_PATH)
        ws = wb.active
        existing = {text(r[0].value) for r in ws.iter_rows(min_row=2) if text(r[0].value)}
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "槽車客戶對照"
        ws.append(MAP_HEADERS)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F4E78")
        for col, w in zip("ABCDEFG", (26, 24, 8, 10, 8, 18, 10)):
            ws.column_dimensions[col].width = w
        ws.freeze_panes = "A2"
        for formula, rng, msg in (('"工業,食品"', "C2:C500", "類別請選 工業 或 食品"),
                                  ('"是,否"', "D2:D500", "計入銷量請選 是 或 否"),
                                  ('"是,待確認"', "E2:E500", "確認請選 是 或 待確認")):
            dv = DataValidation(type="list", formula1=formula, allow_blank=True,
                                showErrorMessage=True, error=msg)
            ws.add_data_validation(dv)
            dv.add(rng)
        existing = set()

    yellow = PatternFill("solid", fgColor="FFF2CC")
    added = 0
    for name, info in names.items():
        if name in existing:
            continue
        pc, why, sure = suggest(name, pcs)
        ws.append([name, pc, "食品" if info["food"] else "工業", "是",
                   "是" if sure else "待確認", why or "找不到對應，請手動填", info["region"]])
        if not sure:
            for c in ws[ws.max_row]:
                c.fill = yellow
        added += 1
    MAP_PATH.parent.mkdir(exist_ok=True)
    wb.save(MAP_PATH)
    print(f"對照表新增 {added} 個名稱：{MAP_PATH}")
    print("請打開檢查黃底（待確認）的列：填正確的「價格表客戶」，確認後把「確認」改成「是」。")


# ---------------- 同步 ----------------

def main(args):
    if args and args[0] == "--suggest":
        write_suggestions(tanker_files(args[1:]))
        return

    files = tanker_files(args)
    if not files:
        raise SystemExit(f"{TANKER_DIR} 裡沒有 .xlsx 檔")
    errors, warns = [], []
    pickups = []
    records, names = read_reports(files, errors, warns, pickups=pickups)
    mapping = read_map()

    for w in warns[:40]:
        print("提醒：", w)
    if len(warns) > 40:
        print(f"提醒：另有 {len(warns) - 40} 則提醒未顯示")
    if errors:
        print(f"\n發現 {len(errors)} 個錯誤，資料庫未更新：")
        for e in errors[:50]:
            print(" -", e)
        sys.exit(1)

    unmapped = sorted(n for n in names if n not in mapping)
    rows = []
    for d, y, m, region, name, kg, cell, fname in records:
        mp = mapping.get(name, {})
        pc = mp.get("price_customer", "")
        rows.append((d, y, m, region, name,
                     pc or name,                       # 統計用客戶名稱
                     pc if mp.get("confirmed") else "",  # 已確認才拿來算金額
                     mp.get("category", "未分類"),
                     1 if mp.get("count", True) else 0,
                     kg, cell, fname))

    with sqlite3.connect(DB_PATH, timeout=DB_TIMEOUT) as conn:
        conn.execute("BEGIN IMMEDIATE")      # 整批替換：查詢不會讀到寫一半的資料
        run_script(conn, """
            DROP TABLE IF EXISTS tanker_deliveries;
            CREATE TABLE tanker_deliveries (
                delivery_date TEXT NOT NULL,   -- YYYY-MM-DD
                year INTEGER NOT NULL,
                month INTEGER NOT NULL,
                region TEXT,
                report_name TEXT NOT NULL,     -- 日報表上的原始名稱
                customer TEXT NOT NULL,        -- 統計用名稱（對照表的價格表客戶，沒有則用原始名稱）
                price_customer TEXT,           -- 已確認對照的價格表客戶，用來算金額
                category TEXT,                 -- 工業 / 食品 / 未分類
                count_in_sales INTEGER NOT NULL,
                qty_kg REAL NOT NULL,
                source_cell TEXT,
                file TEXT
            );
            CREATE INDEX idx_tanker_date ON tanker_deliveries (delivery_date);
            CREATE INDEX idx_tanker_customer ON tanker_deliveries (customer);
        """)
        conn.executemany(
            "INSERT INTO tanker_deliveries VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        run_script(conn, """
            DROP TABLE IF EXISTS tanker_pickups;
            CREATE TABLE tanker_pickups (
                pickup_date TEXT NOT NULL,     -- YYYY-MM-DD
                year INTEGER NOT NULL,
                month INTEGER NOT NULL,
                section TEXT NOT NULL,         -- 工業 / 食品
                supplier TEXT NOT NULL,        -- 拉料地點（供應商）
                trip TEXT,                     -- 第一車、第二車…
                qty_kg REAL NOT NULL,
                in_industrial INTEGER NOT NULL,  -- 1 = 食品區這車在工業區也有記（統計總量時不重複算）
                source_cell TEXT,
                file TEXT
            );
            CREATE INDEX idx_pickup_date ON tanker_pickups (pickup_date);
        """)
        ind = {(p[0], p[4], p[6]) for p in pickups if p[3] == "工業"}
        conn.executemany(
            "INSERT INTO tanker_pickups VALUES (?,?,?,?,?,?,?,?,?,?)",
            [p[:7] + (1 if p[3] == "食品" and (p[0], p[4], p[6]) in ind else 0,) + p[7:]
             for p in pickups])

    by_file = {}
    for r in rows:
        by_file.setdefault(r[11], set()).add((r[1], r[2]))
    for f in files:
        ms = sorted(by_file.get(f.name, []))
        pk = sorted({(p[1], p[2]) for p in pickups if p[8] == f.name})
        parts = []
        if ms:
            parts.append(f"出貨 {len(ms)} 個月（{ms[0][0]-1911}年{ms[0][1]}月～{ms[-1][0]-1911}年{ms[-1][1]}月）")
        if pk:
            parts.append(f"拉料 {len(pk)} 個月（{pk[0][0]-1911}年{pk[0][1]}月～{pk[-1][0]-1911}年{pk[-1][1]}月）")
        print(f"  {f.name}：" + ("、".join(parts) if parts else "沒有匯入任何資料"))
    by_month = {}
    for r in rows:
        if r[8]:
            by_month[(r[1], r[2])] = by_month.get((r[1], r[2]), 0) + r[9]
    for (y, m), kg in sorted(by_month.items()):
        print(f"  {y - 1911}年{m:02d}月：{kg:,.0f} kg")
    print(f"出貨紀錄：{len(rows)} 筆（{len(files)} 個檔案）")
    pm = {}
    for p in pickups:
        pm[(p[1], p[2])] = 1
    if pickups:
        ks = sorted(pm)
        print(f"拉料紀錄：{len(pickups)} 筆（{ks[0][0]-1911}年{ks[0][1]}月～{ks[-1][0]-1911}年{ks[-1][1]}月，{len(ks)} 個月）")
    else:
        print("拉料紀錄：0 筆")
    if unmapped:
        print(f"提醒：{len(unmapped)} 個客戶名稱不在對照表（不會計算金額）："
              + "、".join(unmapped[:15]) + "\n      執行 python sync_tanker.py --suggest 可自動加入對照表")
    print("槽車出貨同步完成！")


if __name__ == "__main__":
    main(sys.argv[1:])
