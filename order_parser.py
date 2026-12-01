"""訂單本子（Google 試算表「115年11月本子」，每天一張「11/10」）的拆解規則。

每一列：品項（乾冰／鋼瓶）、客戶名稱、品名（可多行手打文字）。本檔只負責把文字拆成數量，
不碰網路與資料庫，方便單獨測試。
"""

import os
import re
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

LB_TO_KG = 0.45359237


def _env_set(name: str) -> set[str]:
    return {s.strip() for s in os.getenv(name, "").split(",") if s.strip()}


# 公司內部名稱放在 .env，不寫在程式裡（見 .env.example）
# 自家廠區名稱：客戶名稱以這些字開頭視為廠內調撥，不算客戶訂單
INTERNAL_PREFIXES = _env_set("ORDER_INTERNAL_PREFIXES")
INTERNAL_CUSTOMERS = {"備料"} | INTERNAL_PREFIXES
SKIP_SHEETS = _env_set("ORDER_SKIP_SHEETS")              # 格式不同、不讀的工作表
BORROW_PREFIX = os.getenv("ORDER_BORROW_PREFIX", "").strip()  # 品名以此開頭代表向同業借料

GAS_RULES = [
    # (正規式, 產品, 單價表類別)
    (r"^(食品級)?LCO2", "液態CO2", None),
    (r"^(食品級)?CO2", "CO2鋼瓶", "CO2鋼瓶"),
    (r"^(LN2|液態氮|液氮)", "液態氮", "液態氮"),
    (r"^(LO|液態氧|液氧)", "液態氧", "氧氣"),
    (r"^(LAR|液態氬|液氬)", "液態氬", "氬氣"),
    (r"^(高氬|AR|氬氣)", "氬氣", "氬氣"),
    (r"^(高N2|N2|氮氣)", "氮氣", "氮氣"),
    (r"^(O2|氧氣)", "氧氣", "氧氣"),
    (r"^混合氣", "混合氣", "混合氣"),
    (r"^乙炔", "乙炔", "乙炔"),
    (r"^(零級空氣|AIR)", "空氣", None),
    (r"^(高氦|氦氣|HE)", "氦氣", None),
    (r"^氨氣", "氨氣", None),
]
ACCESSORY = re.compile(r"(保麗龍|保利龍|保溫箱|保溫墊|調壓錶|押金)")


def norm(s: str) -> str:
    s = (s or "").replace("×", "*").replace("＊", "*").replace("Ｘ", "*")
    s = s.replace("（", "(").replace("）", ")").replace("＝", "=").replace("，", ",")
    s = re.sub(r"(?<=\d)\s*[xX]\s*(?=\d|\s*kg|\s*KG|\s)", "*", s)   # 3mmx200kg → 3mm*200kg
    s = re.sub(r"(?<=mm)\s*[xX]", "*", s)
    s = re.sub(r"\s+", "", s)
    return s


def num(s):
    return float(s) if s not in (None, "") else None


def parse_line(raw: str, kind: str, remark: str = "") -> dict | None:
    """拆一行品名。kind：品項欄（乾冰／鋼瓶／空白沿用上一列）。回傳 dict 或 None（略過）。"""
    line = norm(raw)
    if not line:
        return None
    rec = {"raw": raw.strip(), "product": None, "price_category": None, "spec": "",
           "qty": None, "unit": "", "kg": None, "pending": False, "flags": []}
    if "待確認" in line:
        rec["pending"] = True
        line = line.replace("待確認出貨", "").replace("待確認", "")
    if line in ("取消",):
        rec.update(product="取消", flags=["取消"])
        return rec
    if ACCESSORY.search(line):
        m = re.search(r"\*(\d+)", line)
        rec.update(product="耗材", spec=ACCESSORY.search(line).group(1),
                   qty=num(m.group(1)) if m else None, unit="個")
        return rec

    # ---------- 乾冰 ----------
    food = line.startswith("食品級")
    body = line[3:] if food else line
    borrowed = bool(BORROW_PREFIX) and body.startswith(BORROW_PREFIX)
    if borrowed:
        body = body[len(BORROW_PREFIX):]
    m_mm = re.match(r"^(\d+)mm\*?(\d+(?:\.\d+)?)?(?:-(\d+(?:\.\d+)?))?kg", body, re.I)
    m_blk = re.match(r"^(\d+(?:\.\d+)?)kg塊(?:狀)?\*(\d+(?:\.\d+)?)?(塊|kg)", body, re.I)
    m_blk2 = re.match(r"^塊\*(\d+(?:\.\d+)?)?(kg|磅)", body, re.I)
    m_chalk = re.match(r"^粉筆\*(\d+(?:\.\d+)?)?kg", body, re.I)
    m_total = re.search(r"共(\d+)箱=(\d+(?:\.\d+)?)kg", body, re.I)
    m_box = re.match(r"^一箱", body)
    m_mult = re.match(r"^(\d+(?:\.\d+)?)kg\*(\d+(?:\.\d+)?)$", body, re.I)    # 12kg*22
    m_kg = re.match(r"^(\d+(?:\.\d+)?)kg$", body, re.I)
    dry = None
    if m_mm:
        lo, hi = num(m_mm.group(2)), num(m_mm.group(3))
        dry = (f"{m_mm.group(1)}mm", hi if hi else lo)
        if hi:
            rec["pending"] = True
            rec["flags"].append(f"數量是範圍 {m_mm.group(2)}-{m_mm.group(3)}kg，取上限")
    elif m_blk:
        size, n, u = num(m_blk.group(1)), num(m_blk.group(2)), m_blk.group(3)
        dry = (f"{m_blk.group(1)}kg塊", (size * n if u == "塊" else n) if n is not None else None)
    elif m_blk2:
        n, u = num(m_blk2.group(1)), m_blk2.group(2)
        dry = ("塊", (n * LB_TO_KG if u == "磅" else n) if n is not None else None)
        if u == "磅":
            rec["flags"].append("磅換算公斤")
    elif m_chalk:
        dry = ("粉筆", num(m_chalk.group(1)))
    elif m_total:
        dry = ("分裝箱", num(m_total.group(2)))
    elif m_box:
        rec.update(product="說明", flags=["分裝說明，數量以「共…箱=…kg」那行為準"])
        return rec
    elif m_mult and kind != "鋼瓶":
        dry = ("分裝", num(m_mult.group(1)) * num(m_mult.group(2)))
    elif m_kg and kind != "鋼瓶":
        dry = ("", num(m_kg.group(1)))
    if dry:
        spec, kg = dry
        rec.update(product="乾冰", price_category="乾冰", spec=spec + ("(食品級)" if food else ""),
                   kg=round(kg, 2) if kg is not None else None,
                   qty=round(kg, 2) if kg is not None else None, unit="kg")
        if borrowed:
            rec["flags"].append(f"{BORROW_PREFIX}（借料）")
        if kg is None:
            rec["pending"] = True
        return rec

    # ---------- 氣體／鋼瓶 ----------
    for pat, product, pcat in GAS_RULES:
        m = re.match(pat, line, re.I)
        if not m:
            continue
        rest = line[m.end():].lstrip("-")
        rec.update(product=product, price_category=pcat)
        if product == "CO2鋼瓶" and line.startswith("食品級"):
            rec["price_category"] = "CO2鋼瓶(食品級)"
        elif product == "CO2鋼瓶":
            rec["price_category"] = "CO2鋼瓶(工業)"
        if line.upper().startswith("高"):
            rec["spec"] = "高純度"
        sz = re.match(r"^(\d+(?:\.\d+)?)(kg|米|L)", rest, re.I)
        if sz:
            rec["spec"] = (rec["spec"] + " " if rec["spec"] else "") + sz.group(1) + sz.group(2).lower().replace("l", "L")
        q = re.search(r"\*(\d+(?:\.\d+)?)?(支|桶|吊|L|個)", rest, re.I)
        if q:
            rec["qty"], rec["unit"] = num(q.group(1)), q.group(2).replace("l", "L")
        elif not rest:
            # 只寫「LN2」：數量常寫在備註，例如「2桶」
            r2 = re.search(r"(\d+(?:\.\d+)?)\s*(桶|支|L)", remark or "")
            if r2:
                rec["qty"], rec["unit"] = num(r2.group(1)), r2.group(2)
                rec["flags"].append("數量取自備註")
        if rec["qty"] is None:
            rec["pending"] = True
        par = re.search(r"\(([^)]*)\)", rest)
        if par:
            rec["spec"] = (rec["spec"] + " " if rec["spec"] else "") + par.group(1)
        return rec

    # 鋼瓶沒寫氣體：「30kg*8支」→ 推定 CO2 鋼瓶；「20支」→ 可樂瓶
    m = re.match(r"^(\d+(?:\.\d+)?)kg\*(\d+)?支", line, re.I)
    if m and kind in ("鋼瓶", ""):
        rec.update(product="CO2鋼瓶", price_category="CO2鋼瓶(工業)", spec=f"{m.group(1)}kg",
                   qty=num(m.group(2)), unit="支", flags=["沒寫氣體，推定為 CO2"])
        rec["pending"] = rec["qty"] is None
        return rec
    m = re.match(r"^(\d+)支", line)
    if m and kind in ("鋼瓶", ""):
        rec.update(product="可樂瓶", price_category=None, qty=num(m.group(1)), unit="支")
        return rec

    rec.update(product="無法辨識", pending=True)
    return rec


def parse_sheet(rows: list[list[str]]):
    """一天一張的內容（第 1 列日期、第 2 列欄位名稱）→ 訂單紀錄 list。"""
    if len(rows) < 2:
        return []
    head = [str(h).strip() for h in rows[1]]
    col = {name: i for i, name in enumerate(head) if name}
    need = ("客戶名稱", "品名")
    if not all(n in col for n in need):
        return []

    def cell(r, name):
        i = col.get(name)
        return str(r[i]).strip() if i is not None and i < len(r) and r[i] is not None else ""

    out, region = [], ""
    last_cust, last_kind = "", ""
    for idx, r in enumerate(rows[2:], start=3):
        r = [("" if v is None else str(v)) for v in r]
        filled = [v for v in r if v.strip()]
        if not filled:
            continue
        if len(filled) == 1 and r and r[0].strip() and not cell(r, "品名"):
            region = r[0].strip()                     # 嘉義／高雄／水上 分區列
            last_cust, last_kind = "", ""
            continue
        kind = cell(r, "品項").replace("_", "")
        cust = re.sub(r"[❄️\s]+", "", cell(r, "客戶名稱"))
        product_text = cell(r, "品名")
        remark = cell(r, "備註")
        key = cell(r, "key單")
        if cust:
            last_cust, last_kind = cust, kind or last_kind
        else:
            cust = last_cust
            kind = kind or last_kind
        if not product_text or not cust:
            continue
        lines = [ln for ln in product_text.split("\n") if ln.strip()]
        for li, ln in enumerate(lines):
            rec = parse_line(ln, kind, remark if len(lines) == 1 else "")
            if rec is None or rec["product"] == "說明":
                continue
            flags = rec["flags"]
            if cust in INTERNAL_CUSTOMERS or any(cust.startswith(n) for n in INTERNAL_PREFIXES):
                flags.append("廠內（非客戶訂單）")
            if key.startswith("借"):
                flags.append("借料")
            if "不計價" in remark:
                flags.append("不計價")
            if "取消" in remark or rec["product"] == "取消":
                flags.append("取消")
            rec.update(region=region, customer=cust, kind=kind, remark=remark, key=key,
                       row=idx, line=li + 1)
            out.append(rec)
    return out
