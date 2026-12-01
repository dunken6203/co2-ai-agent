"""把 Google 試算表的訂單本子（例如「115年11月本子」，每天一張「11/10」）同步到 database/co2.db。

資料來源（可同時使用）：
  1. Google 試算表（建議）：服務帳戶唯讀讀取
       GOOGLE_SERVICE_ACCOUNT_FILE  服務帳戶金鑰 json 路徑
       ORDER_DRIVE_FOLDER_ID        放每月本子的雲端資料夾 ID（自動找「xxx年xx月本子」）
       ORDER_SHEET_IDS              或直接列出試算表 ID，逗號分隔
  2. 手動下載的 .xlsx：放在 order_excel 資料夾（ORDER_EXCEL_DIR），檔名或第 1 張工作表要有「115年11月」
  3. 測試：python sync_orders.py --fixture 測試資料.json --title 115年11月本子

只讀不寫 Google 試算表。Google 有變動的試算表才會重新讀取（依雲端的修改時間）。
"""

import json
import os
import re
import sqlite3
import sys
import warnings
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

import order_parser as op

warnings.filterwarnings("ignore", category=UserWarning)

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
DB_PATH = BASE_DIR / "database" / "co2.db"
SA_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
FOLDER_ID = os.getenv("ORDER_DRIVE_FOLDER_ID", "").strip()
SHEET_IDS = [s.strip() for s in os.getenv("ORDER_SHEET_IDS", "").split(",") if s.strip()]
EXCEL_DIR = Path(os.getenv("ORDER_EXCEL_DIR", BASE_DIR / "order_excel"))
TITLE_RE = re.compile(r"(\d{2,3})\s*年\s*(\d{1,2})\s*月")
DAY_RE = re.compile(r"^\s*(\d{1,2})\s*[/\-_.]\s*(\d{1,2})\s*$")
SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly",
          "https://www.googleapis.com/auth/drive.metadata.readonly"]


# ---------------- 拆解一份本子 ----------------

def parse_book(title: str, sheets: dict[str, list[list[str]]], source_id: str, warns: list):
    m = TITLE_RE.search(title)
    if not m:
        warns.append(f"「{title}」：標題沒有「xxx年xx月」，無法判斷年份，略過")
        return []
    year = int(m.group(1)) + 1911
    out = []
    for sheet_title, rows in sheets.items():
        if sheet_title.strip() in op.SKIP_SHEETS:
            continue
        dm = DAY_RE.match(sheet_title)
        if not dm:
            continue
        mon, day = int(dm.group(1)), int(dm.group(2))
        try:
            d = date(year, mon, day).isoformat()
        except ValueError:
            warns.append(f"「{title}」{sheet_title}：日期不存在，略過")
            continue
        for r in op.parse_sheet(rows):
            out.append((
                d, r["region"], r["customer"], r["kind"], r["product"], r["price_category"] or "",
                r["spec"], r["qty"], r["unit"], r["kg"], 1 if r["pending"] else 0,
                "、".join(r["flags"]), r["raw"], r["remark"], r["key"],
                f"{sheet_title}!第{r['row']}列", title, source_id,
            ))
    return out


# ---------------- Google ----------------

def google_token():
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    creds = service_account.Credentials.from_service_account_file(SA_FILE, scopes=SCOPES)
    creds.refresh(Request())
    return creds.token


def google_books(warns):
    """回傳 [(id, title, modified_time)]。"""
    token = google_token()
    h = {"Authorization": f"Bearer {token}"}
    books = {}
    with httpx.Client(timeout=60, headers=h) as c:
        if FOLDER_ID:
            q = (f"'{FOLDER_ID}' in parents and trashed=false and "
                 "mimeType='application/vnd.google-apps.spreadsheet'")
            r = c.get("https://www.googleapis.com/drive/v3/files", params={
                "q": q, "fields": "files(id,name,modifiedTime)", "pageSize": 1000,
                "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
            r.raise_for_status()
            for f in r.json().get("files", []):
                if TITLE_RE.search(f["name"]) and "本子" in f["name"]:
                    books[f["id"]] = (f["name"], f["modifiedTime"])
        for sid in SHEET_IDS:
            r = c.get(f"https://www.googleapis.com/drive/v3/files/{sid}", params={
                "fields": "id,name,modifiedTime", "supportsAllDrives": "true"})
            if r.status_code == 200:
                f = r.json()
                books[sid] = (f["name"], f["modifiedTime"])
            else:
                # 沒開 Drive API 時仍可讀，只是每次都重讀
                r2 = c.get(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}",
                           params={"fields": "properties.title"})
                if r2.status_code != 200:
                    warns.append(f"試算表 {sid} 讀不到（{r2.status_code}），請確認已共用給服務帳戶")
                    continue
                books[sid] = (r2.json()["properties"]["title"], "")
    return token, [(k, v[0], v[1]) for k, v in books.items()]


def google_read(token, sid):
    h = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=120, headers=h) as c:
        r = c.get(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}",
                  params={"fields": "properties.title,sheets.properties.title"})
        r.raise_for_status()
        meta = r.json()
        titles = [s["properties"]["title"] for s in meta["sheets"]]
        ranges = [f"'{t}'!A1:P400" for t in titles if DAY_RE.match(t)]
        sheets = {}
        for i in range(0, len(ranges), 40):
            r = c.get(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values:batchGet",
                      params=[("ranges", x) for x in ranges[i:i + 40]])
            r.raise_for_status()
            for vr in r.json().get("valueRanges", []):
                t = vr["range"].split("!")[0].strip("'")
                sheets[t] = vr.get("values", [])
    return meta["properties"]["title"], sheets


# ---------------- 手動下載的 xlsx ----------------

def excel_books(warns):
    from openpyxl import load_workbook
    out = []
    if not EXCEL_DIR.is_dir():
        return out
    for p in sorted(EXCEL_DIR.glob("*.xlsx")):
        if p.name.startswith("~$"):
            continue
        wb = load_workbook(p, read_only=True, data_only=True)
        title = p.stem
        if not TITLE_RE.search(title):
            warns.append(f"{p.name}：檔名沒有「xxx年xx月」，略過")
            continue
        sheets = {ws.title: [["" if v is None else str(v) for v in row]
                             for row in ws.iter_rows(values_only=True)] for ws in wb.worksheets}
        wb.close()
        mtime = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()
        out.append((f"file:{p.name}", title, mtime, sheets))
    return out


# ---------------- 主程式 ----------------

def ensure_tables(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            order_date TEXT NOT NULL,      -- YYYY-MM-DD（本子上的日期）
            region TEXT,                   -- 嘉義／高雄／水上
            customer TEXT NOT NULL,
            kind TEXT,                     -- 品項欄：乾冰／鋼瓶
            product TEXT NOT NULL,         -- 乾冰、CO2鋼瓶、液態氮、氬氣、可樂瓶、耗材…
            price_category TEXT,           -- 對應單價表的產品類別
            spec TEXT,                     -- 3mm、16mm、塊、30kg、7米…
            qty REAL,                      -- 數量（乾冰為 kg）
            unit TEXT,                     -- kg／支／桶／L／吊／個
            kg REAL,                       -- 乾冰公斤數
            pending INTEGER NOT NULL,      -- 1 = 待確認或沒填數量
            flags TEXT,                    -- 廠內、借料、不計價、取消、推定…
            raw_text TEXT,
            remark TEXT,
            key_no TEXT,
            source_cell TEXT,
            book_title TEXT,
            source_id TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_orders_date ON orders (order_date);
        CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders (customer);
        CREATE TABLE IF NOT EXISTS order_sources (
            source_id TEXT PRIMARY KEY,
            title TEXT,
            modified_time TEXT,
            synced_at TEXT,
            rows INTEGER
        );
    """)


def save_book(conn, sid, title, mtime, rows):
    conn.execute("DELETE FROM orders WHERE source_id = ?", (sid,))
    conn.executemany("INSERT INTO orders VALUES (" + ",".join("?" * 18) + ")", rows)
    conn.execute("INSERT OR REPLACE INTO order_sources VALUES (?,?,?,?,?)",
                 (sid, title, mtime, datetime.now().isoformat(timespec="seconds"), len(rows)))


DB_TIMEOUT = 60      # 資料庫正忙時最多等幾秒


def main(args):
    warns = []
    DB_PATH.parent.mkdir(exist_ok=True)

    # 1. 先讀出已同步過的版本（短暫連線，不佔用資料庫）
    with sqlite3.connect(DB_PATH, timeout=DB_TIMEOUT) as conn:
        ensure_tables(conn)
        known = {r[0]: r[1] for r in conn.execute("SELECT source_id, modified_time FROM order_sources")}
    conn.close()

    # 2. 讀取有變動的本子（可能要幾十秒，這段時間不碰資料庫）
    books = []      # (source_id, title, modified_time, rows, 來源說明)
    if args and args[0] == "--fixture":
        fx = json.load(open(args[1], encoding="utf-8"))
        title = args[args.index("--title") + 1] if "--title" in args else Path(args[1]).stem
        books.append((f"fixture:{title}", title, "", parse_book(title, fx, f"fixture:{title}", warns), "測試資料"))
    else:
        if SA_FILE and (FOLDER_ID or SHEET_IDS):
            if not Path(SA_FILE).is_file():
                raise SystemExit(f"找不到服務帳戶金鑰：{SA_FILE}")
            token, found = google_books(warns)
            for sid, title, mtime in found:
                if mtime and known.get(sid) == mtime:
                    continue                       # 沒有變動
                real_title, sheets = google_read(token, sid)
                books.append((sid, real_title, mtime, parse_book(real_title, sheets, sid, warns), "Google"))
        for sid, title, mtime, sheets in excel_books(warns):
            if known.get(sid) == mtime:
                continue
            books.append((sid, title, mtime, parse_book(title, sheets, sid, warns), "xlsx"))
        has_xlsx = EXCEL_DIR.is_dir() and any(EXCEL_DIR.glob("*.xlsx"))
        if not SA_FILE and not has_xlsx:
            print("提醒：沒有設定 Google 服務帳戶，order_excel 資料夾也沒有檔案")

    # 3. 一次寫入（通常不到一秒）；正忙時最多等 DB_TIMEOUT 秒
    with sqlite3.connect(DB_PATH, timeout=DB_TIMEOUT) as conn:
        if books:
            conn.execute("BEGIN IMMEDIATE")
            for sid, title, mtime, rows, src in books:
                save_book(conn, sid, title, mtime, rows)
        tot = conn.execute("SELECT COUNT(*), MIN(order_date), MAX(order_date) FROM orders").fetchone()
    conn.close()

    for sid, title, mtime, rows, src in books:
        print(f"{title}：{len(rows)} 筆（{src}）")
    if not books:
        print("訂單本子沒有變動")
    for w in warns[:30]:
        print("提醒：", w)
    print(f"訂單紀錄：{tot[0]} 筆（{tot[1]} ~ {tot[2]}）")
    print("訂單同步完成！")

if __name__ == "__main__":
    main(sys.argv[1:])
