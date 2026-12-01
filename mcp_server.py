
import re
import sqlite3
from datetime import date
from pathlib import Path
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

# 使用絕對路徑，避免從不同目錄啟動時找不到資料庫
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database" / "co2.db"

mcp = MCPServer("LengYan CO2 Sales")


def query_db(sql: str, params: tuple = ()) -> list[dict]:
    """執行預先定義的唯讀 SQL 查詢。"""

    if not DB_PATH.is_file():
        raise FileNotFoundError(
            f"找不到資料庫：{DB_PATH}"
        )

    # 使用 SQLite 唯讀模式
    with sqlite3.connect(
        DB_PATH.as_uri() + "?mode=ro",
        uri=True,
        timeout=30,          # 同步程式寫入中時等待，不直接報 database is locked
    ) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, params).fetchall()

    return [dict(row) for row in rows]


@mcp.tool()
def get_customers() -> list[dict]:
    """取得所有客戶及其訂單數量。"""

    return query_db("""
        SELECT
            customer AS customer_name,
            COUNT(*) AS order_count
        FROM sales
        GROUP BY customer
        ORDER BY customer
    """)


@mcp.tool()
def get_sales_summary() -> list[dict]:
    """統計各業務人員的訂單數、銷售量及銷售金額。"""

    return query_db("""
        SELECT
            employee,
            COUNT(*) AS order_count,
            SUM(quantity) AS total_quantity_kg,
            ROUND(
                SUM(quantity * unit_price), 2
            ) AS total_revenue
        FROM sales
        GROUP BY employee
        ORDER BY total_revenue DESC
    """)


@mcp.tool()
def get_customer_orders(customer: str) -> list[dict]:
    """依客戶名稱查詢訂單明細（部分比對，輸入「甲電子」或「甲電子公司」的一部分都可）。

    Args:
        customer: 客戶名稱或其中一部分，例如甲電子。
    """

    return query_db("""
        SELECT
            employee,
            order_id,
            sale_date,
            customer,
            product,
            quantity,
            unit_price,
            ROUND(
                quantity * unit_price, 2
            ) AS amount
        FROM sales
        WHERE customer LIKE '%' || ? || '%'
           OR ? LIKE '%' || customer || '%'
        ORDER BY sale_date DESC, order_id
    """, (customer.strip(), customer.strip()))


GROUP_COLUMNS = {
    "product": "product",
    "employee": "employee",
    "customer": "customer",
}


@mcp.tool()
def get_sales_stats(
    group_by: str = "product",
    start_date: str = "",
    end_date: str = "",
    product: str = "",
) -> list[dict]:
    """依產品、業務人員或客戶分組統計訂單數、銷售量(kg)與銷售金額，可限定日期區間與產品。
    問到「某產品總共賣多少」「某段期間業績」「哪個產品賣最好」時使用。

    Args:
        group_by: 分組方式，只能是 product（產品）、employee（業務人員）、customer（客戶）。
        start_date: 起始日期（含），格式 YYYY-MM-DD，不限制則留空。
        end_date: 結束日期（含），格式 YYYY-MM-DD，不限制則留空。
        product: 只統計某產品（部分比對，例如 液態CO2、乾冰），不限制則留空。
    """

    column = GROUP_COLUMNS.get(group_by.strip().lower())
    if column is None:
        raise ToolError("group_by 只能是 product、employee 或 customer")

    conditions = []
    params = []

    for value, op in ((start_date, ">="), (end_date, "<=")):
        if value.strip():
            # 驗證日期格式，避免錯誤日期造成比對結果不正確
            try:
                d = date.fromisoformat(value.strip()).isoformat()
            except ValueError:
                raise ToolError(f"日期格式錯誤：{value}，請使用 YYYY-MM-DD")
            conditions.append(f"sale_date {op} ?")
            params.append(d)

    if product.strip():
        conditions.append("product LIKE '%' || ? || '%'")
        params.append(product.strip())

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    return query_db(f"""
        SELECT
            {column} AS group_name,
            COUNT(*) AS order_count,
            SUM(quantity) AS total_quantity_kg,
            ROUND(SUM(quantity * unit_price), 2) AS total_revenue,
            MIN(sale_date) AS first_date,
            MAX(sale_date) AS last_date
        FROM sales
        {where}
        GROUP BY {column}
        ORDER BY total_revenue DESC
    """, tuple(params))


# ---------- 價格查詢（資料來自 sync_prices.py 同步的 price_history） ----------

PRICE_CATEGORIES = ("液態CO2(槽車)", "CO2鋼瓶(工業)", "CO2鋼瓶(食品級)", "乾冰",
                    "氧氣", "氮氣", "液態氮", "氬氣", "混合氣", "乙炔")


def _price_rows(customer: str, category: str = "", item: str = "") -> list[dict]:
    customer = customer.strip()
    if not customer:
        raise ToolError("請提供客戶名稱（可只打一部分）")
    if category.strip() and category.strip() not in PRICE_CATEGORIES:
        raise ToolError(f"產品類別只能是：{'、'.join(PRICE_CATEGORIES)}")
    try:
        return query_db("""
            SELECT category, customer, item, effective_date, unit_price,
                   unit, status, needs_review, note
            FROM price_history
            WHERE (customer LIKE '%' || ? || '%' OR ? LIKE '%' || customer || '%')
              AND (? = '' OR category = ?)
              AND (? = '' OR item LIKE '%' || ? || '%')
            ORDER BY category, customer, item, effective_date
        """, (customer, customer, category.strip(), category.strip(),
              item.strip(), item.strip()))
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            raise ToolError("資料庫還沒有價格資料，請先執行 python sync_prices.py")
        raise


@mcp.tool()
def search_price_customers(keyword: str = "", category: str = "") -> list[dict]:
    """列出價格表中的客戶與品項數，用來確認客戶正確名稱。

    Args:
        keyword: 客戶名稱關鍵字，留空列出全部。
        category: 產品類別：液態CO2(槽車)、CO2鋼瓶(工業)、CO2鋼瓶(食品級)、乾冰、氧氣、氮氣、液態氮、氬氣、混合氣、乙炔，留空不限制。
    """
    try:
        return query_db("""
            SELECT category, customer, COUNT(DISTINCT item) AS item_count,
                   MAX(effective_date) AS last_record_date
            FROM price_history
            WHERE (? = '' OR customer LIKE '%' || ? || '%')
              AND (? = '' OR category = ?)
            GROUP BY category, customer
            ORDER BY category, customer
        """, (keyword.strip(), keyword.strip(), category.strip(), category.strip()))
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            raise ToolError("資料庫還沒有價格資料，請先執行 python sync_prices.py")
        raise


@mcp.tool()
def get_current_price(customer: str, category: str = "", item: str = "") -> list[dict]:
    """查詢客戶「目前有效」的單價（今天以前最新生效的一筆），以及已排定但尚未生效的調價。
    問到「某客戶現在多少錢」「報價是多少」時使用。

    回傳欄位：current_price 為目前單價（狀態不是「有效」時為空，請看 status 與 last_price）；
    scheduled_* 為未來的預定調價；needs_review 為 true 表示原始資料需人工確認，回答時要提醒。

    Args:
        customer: 客戶名稱或其中一部分。
        category: 產品類別：液態CO2(槽車)、CO2鋼瓶(工業)、CO2鋼瓶(食品級)、乾冰、氧氣、氮氣、液態氮、氬氣、混合氣、乙炔，留空不限制。
        item: 品項規格關鍵字，例如 3mm、45KG，留空不限制。
    """
    return _current_records(_price_rows(customer, category, item))[:100]


def _current_records(all_rows: list[dict]) -> list[dict]:
    """依每個 客戶×品項 算出目前價格（今天以前最新生效的一筆）與預定調價。"""
    today = date.today().isoformat()
    groups: dict[tuple, list[dict]] = {}
    for r in all_rows:
        groups.setdefault((r["category"], r["customer"], r["item"]), []).append(r)

    results = []
    for (cat, cust, itm), rows in groups.items():
        dated = [r for r in rows if r["effective_date"]]
        past = [r for r in dated if r["effective_date"] <= today]
        future = [r for r in dated if r["effective_date"] > today]
        priced = [r for r in past if r["unit_price"] is not None]

        rec = {"category": cat, "customer": cust, "item": itm}
        if past:
            latest_date = max(r["effective_date"] for r in past)
            latest = [r for r in past if r["effective_date"] == latest_date]
            top = latest[0]
            rec.update(
                status=top["status"],
                effective_date=latest_date,
                current_price=top["unit_price"] if top["status"] == "有效" else None,
                unit=top["unit"],
                needs_review=bool(top["needs_review"]),
                note=top["note"],
            )
            prices = {r["unit_price"] for r in latest if r["unit_price"] is not None}
            if len(prices) > 1:
                rec["warning"] = f"同一天有不同價格 {sorted(prices)}，請人工確認"
        else:
            rec.update(status="無已生效紀錄", current_price=None)

        if priced:
            lp = max(priced, key=lambda r: r["effective_date"])
            rec["last_price"] = lp["unit_price"]
            rec["last_price_date"] = lp["effective_date"]
            if rec.get("status") == "沿用前價":
                # 「不調漲」＝沿用上一次的有效單價
                rec["current_price"] = lp["unit_price"]
                rec["note"] = (rec.get("note") or "") + f"（沿用 {lp['effective_date']} 的單價）"
        if future:
            nf = min(future, key=lambda r: r["effective_date"])
            rec["scheduled_date"] = nf["effective_date"]
            rec["scheduled_price"] = nf["unit_price"]
            rec["scheduled_status"] = nf["status"]
        results.append(rec)

    return results


@mcp.tool()
def get_price_history(
    customer: str,
    category: str = "",
    item: str = "",
    start_date: str = "",
    end_date: str = "",
) -> list[dict]:
    """查詢客戶的歷史調價紀錄（依日期排序），可限定產品類別、品項與日期區間。
    問到「價格變化」「以前賣多少」「漲了多少」時使用。

    Args:
        customer: 客戶名稱或其中一部分。
        category: 產品類別：液態CO2(槽車)、CO2鋼瓶(工業)、CO2鋼瓶(食品級)、乾冰、氧氣、氮氣、液態氮、氬氣、混合氣、乙炔，留空不限制。
        item: 品項規格關鍵字，留空不限制。
        start_date: 起始日期（含），YYYY-MM-DD，留空不限制。
        end_date: 結束日期（含），YYYY-MM-DD，留空不限制。
    """
    bounds = []
    for v in (start_date, end_date):
        if v.strip():
            try:
                bounds.append(date.fromisoformat(v.strip()).isoformat())
            except ValueError:
                raise ToolError(f"日期格式錯誤：{v}，請使用 YYYY-MM-DD")
        else:
            bounds.append("")
    lo, hi = bounds
    rows = [
        r for r in _price_rows(customer, category, item)
        if r["effective_date"]
        and (not lo or r["effective_date"] >= lo)
        and (not hi or r["effective_date"] <= hi)
    ]
    for r in rows:
        r["needs_review"] = bool(r["needs_review"])
    return rows[:300]


@mcp.tool()
def rank_current_prices(
    category: str,
    item: str = "",
    order: str = "desc",
    limit: int = 10,
    updated_within_months: int = 36,
    unit: str = "",
) -> dict:
    """比較同一產品類別「所有客戶」的目前單價並排名，同時回傳最高、最低、平均。
    問到「誰的單價最高／最低」「價格排名」「平均賣多少」「哪些客戶低於某價格」時使用。
    只計入狀態為「有效」的目前價格，且只比較同一種計價單位（元/kg 與 元/支 不混排）。
    問「均價／平均單價」時：summary.mixed_items 為 true 代表混了不同規格（例如液氮 175L 與 10L），
    不可只報整體 avg_price，要依 summary.by_item 分規格回答；液態容器另有每公升均價 avg_price_per_liter。
    牌價很多是多年前定的，問均價時建議 updated_within_months=0 並說明各價格的生效年份。
    預設排除超過 36 個月沒更新的舊價格；summary 會列出被排除的筆數與其他單位，回答時要說明比較範圍。
    不同品項規格（例如乾冰 3mm 與塊狀、不同鋼瓶容量）單價基準不同，回答時請註明品項，必要時用 item 篩選。

    Args:
        category: 產品類別，必填：液態CO2(槽車)、CO2鋼瓶(工業)、CO2鋼瓶(食品級)、乾冰、氧氣、氮氣、液態氮、氬氣、混合氣、乙炔。
        item: 品項規格關鍵字，例如 3mm、塊狀、45KG，留空不限制。
        order: desc 由高到低（預設），asc 由低到高。
        limit: 回傳前幾名，預設 10，最多 100。
        updated_within_months: 只比較最近幾個月內有更新的價格，預設 36，0 表示不限制。
        unit: 計價單位，例如 元/kg、元/支；留空時自動採用筆數最多的單位。
    """
    category = category.strip()
    if category not in PRICE_CATEGORIES:
        raise ToolError(f"產品類別只能是：{'、'.join(PRICE_CATEGORIES)}")
    if order not in ("desc", "asc"):
        raise ToolError("order 只能是 desc 或 asc")
    limit = max(1, min(int(limit), 100))

    try:
        rows = query_db("""
            SELECT category, customer, item, effective_date, unit_price,
                   unit, status, needs_review, note
            FROM price_history
            WHERE category = ?
              AND (? = '' OR item LIKE '%' || ? || '%')
            ORDER BY customer, item, effective_date
        """, (category, item.strip(), item.strip()))
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            raise ToolError("資料庫還沒有價格資料，請先執行 python sync_prices.py")
        raise

    if not rows:
        raise ToolError(
            f"資料庫裡沒有「{category}」的價格資料" + (f"（品項含「{item}」）" if item.strip() else "")
            + "。若單價表裡有這類價格，請先執行 python sync_prices.py 同步。")
    current = [
        r for r in _current_records(rows)
        if r.get("status") in ("有效", "沿用前價") and r.get("current_price") is not None
    ]
    stale_excluded = 0
    if updated_within_months > 0:
        cutoff = date.today()
        y, m = divmod(cutoff.month - 1 - updated_within_months, 12)
        cutoff = cutoff.replace(year=cutoff.year + y, month=m + 1, day=1).isoformat()
        kept = [r for r in current if r["effective_date"] >= cutoff]
        stale_excluded = len(current) - len(kept)
        current = kept

    # 只比較同一種計價單位（「元/kg(推定)」視為 元/kg）
    def norm(u):
        return (u or "").replace("(推定)", "")
    unit_counts: dict[str, int] = {}
    for r in current:
        unit_counts[norm(r.get("unit"))] = unit_counts.get(norm(r.get("unit")), 0) + 1
    chosen = unit.strip() or (max(unit_counts, key=unit_counts.get) if unit_counts else "")
    other_units = {u: n for u, n in unit_counts.items() if u != chosen}
    current = [r for r in current if norm(r.get("unit")) == chosen]

    current.sort(key=lambda r: r["current_price"], reverse=(order == "desc"))
    prices = [r["current_price"] for r in current]

    # 依品項規格分開統計：不同容量／規格的單價不能直接平均
    by_item: dict[str, list[float]] = {}
    for r in current:
        by_item.setdefault(r["item"], []).append(r["current_price"])
    item_stats = []
    for it, ps in by_item.items():
        st = {"item": it, "count": len(ps), "avg_price": round(sum(ps) / len(ps), 1),
              "min_price": min(ps), "max_price": max(ps)}
        lit = re.search(r"(\d+(?:\.\d+)?)\s*L\b", it, re.I)
        if lit:
            st["avg_price_per_liter"] = round(st["avg_price"] / float(lit.group(1)), 1)
        item_stats.append(st)
    item_stats.sort(key=lambda x: -x["count"])
    per_liter = []
    for r in current:
        lit = re.search(r"(\d+(?:\.\d+)?)\s*L\b", r["item"], re.I)
        if lit:
            per_liter.append(r["current_price"] / float(lit.group(1)))
    summary = {
        "category": category,
        "item_filter": item.strip(),
        "compared_count": len(prices),
        "max_price": max(prices) if prices else None,
        "min_price": min(prices) if prices else None,
        "avg_price": round(sum(prices) / len(prices), 2) if prices else None,
        "unit": chosen,
        "mixed_items": len(by_item) > 1,
        "by_item": item_stats[:15],
        "avg_price_per_liter": round(sum(per_liter) / len(per_liter), 1) if per_liter else None,
        "excluded_other_units": other_units,
        "excluded_stale_count": stale_excluded,
        "updated_within_months": updated_within_months,
        "items": sorted({r["item"] for r in current})[:30],
    }
    ranking = [
        {
            "rank": i,
            "customer": r["customer"],
            "item": r["item"],
            "current_price": r["current_price"],
            "unit": r.get("unit"),
            "effective_date": r["effective_date"],
            "needs_review": r.get("needs_review", False),
        }
        for i, r in enumerate(current[:limit], start=1)
    ]
    return {"summary": summary, "ranking": ranking}


# ---------- 槽車出貨量（資料來自 sync_tanker.py 同步的 tanker_deliveries） ----------

TANKER_GROUPS = {
    "customer": "customer",
    "month": "month",
    "day": "day",
    "region": "region",
    "category": "category",
}


def _price_finder():
    """回傳 f(price_customer, 日期) → (單價或 None, 原因)。用 price_history 找該日期有效的槽車單價。"""
    cache: dict[str, list[dict]] = {}

    def find(pc: str, day: str):
        if not pc:
            return None, "客戶對照未確認"
        if pc not in cache:
            cache[pc] = query_db("""
                SELECT effective_date, unit_price, status FROM price_history
                WHERE category = '液態CO2(槽車)' AND customer = ?
                  AND effective_date IS NOT NULL
                ORDER BY effective_date
            """, (pc,))
        hit = None
        for r in cache[pc]:
            if r["effective_date"] <= day:
                hit = r
            else:
                break
        if hit is None:
            return None, "出貨日之前沒有單價紀錄"
        if hit["status"] != "有效" or hit["unit_price"] is None:
            return None, f"當時單價狀態為「{hit['status']}」"
        return hit["unit_price"], ""

    return find


@mcp.tool()
def get_tanker_sales(
    customer: str = "",
    start_date: str = "",
    end_date: str = "",
    group_by: str = "customer",
    region: str = "",
    category: str = "",
    include_amount: bool = True,
    limit: int = 30,
) -> dict:
    """查詢液態CO2 槽車出貨量（公斤、趟數），並用「出貨當天有效的單價 × 公斤數」估算金額。
    問到「槽車出貨量／銷量」「某客戶這個月出了多少」「哪個客戶出最多」「每月出貨趨勢」「出貨金額」時使用。

    金額是依價格表估算（牌價 × kg），未含稅、運費、折讓，回答時要說明是「估計金額」。
    summary.amount_missing 會列出無法估算金額的客戶與原因（例如客戶對照未確認、當時未報價），回答時要提醒。
    summary.data_until 是資料中最後一筆出貨日，回答「本月」等問題時要說明資料只到這一天。

    Args:
        customer: 客戶名稱或其中一部分，留空為全部客戶。
        start_date: 起始日期（含），YYYY-MM-DD，留空為今年 1 月 1 日。
        end_date: 結束日期（含），YYYY-MM-DD，留空為今天。
        group_by: 分組方式：customer（客戶，預設）、month（每月）、day（每天出貨明細）、region（地區）、category（工業/食品）。
        region: 地區關鍵字，例如 彰化、台南，留空不限制。
        category: 工業 或 食品，留空不限制。
        include_amount: 是否估算金額，預設 true。
        limit: 最多回傳幾組，預設 30，最多 400。
    """
    if group_by not in TANKER_GROUPS:
        raise ToolError("group_by 只能是 customer、month、day、region、category")
    today = date.today()
    try:
        lo = date.fromisoformat(start_date.strip()).isoformat() if start_date.strip() else f"{today.year}-01-01"
        hi = date.fromisoformat(end_date.strip()).isoformat() if end_date.strip() else today.isoformat()
    except ValueError:
        raise ToolError("日期格式錯誤，請使用 YYYY-MM-DD")
    limit = max(1, min(int(limit), 400))

    try:
        rows = query_db("""
            SELECT delivery_date, region, report_name, customer, price_customer,
                   category, qty_kg
            FROM tanker_deliveries
            WHERE count_in_sales = 1
              AND delivery_date BETWEEN ? AND ?
              AND (? = '' OR customer LIKE '%' || ? || '%'
                   OR report_name LIKE '%' || ? || '%'
                   OR ? LIKE '%' || customer || '%')
              AND (? = '' OR region LIKE '%' || ? || '%')
              AND (? = '' OR category = ?)
            ORDER BY delivery_date
        """, (lo, hi, customer.strip(), customer.strip(), customer.strip(), customer.strip(),
              region.strip(), region.strip(), category.strip(), category.strip()))
        data_until = query_db("SELECT MAX(delivery_date) AS d FROM tanker_deliveries")[0]["d"]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            raise ToolError("資料庫還沒有槽車出貨資料，請先執行 python sync_tanker.py")
        raise

    find_price = _price_finder()
    groups: dict[str, dict] = {}
    missing: dict[str, str] = {}
    total_kg = total_amount = priced_kg = 0.0

    for r in rows:
        key = {
            "customer": r["customer"],
            "month": r["delivery_date"][:7],
            "day": r["delivery_date"],
            "region": r["region"] or "未填",
            "category": r["category"] or "未分類",
        }[group_by]
        g = groups.setdefault(key, {
            group_by: key, "qty_kg": 0.0, "trips": 0, "first_date": r["delivery_date"],
            "last_date": r["delivery_date"], "customers": set(),
        })
        g["qty_kg"] += r["qty_kg"]
        g["trips"] += 1
        g["last_date"] = r["delivery_date"]
        g["customers"].add(r["customer"])
        total_kg += r["qty_kg"]

        if include_amount:
            price, why = find_price(r["price_customer"], r["delivery_date"])
            if price is None:
                missing.setdefault(r["customer"], why)
                g["kg_without_price"] = g.get("kg_without_price", 0.0) + r["qty_kg"]
            else:
                amt = r["qty_kg"] * price
                g["est_amount"] = g.get("est_amount", 0.0) + amt
                g["_priced_kg"] = g.get("_priced_kg", 0.0) + r["qty_kg"]
                total_amount += amt
                priced_kg += r["qty_kg"]

    out = []
    for g in groups.values():
        priced = g.pop("_priced_kg", 0.0)
        custs = g.pop("customers")
        if group_by == "day":
            g["customers"] = sorted(custs)
        elif group_by != "customer":
            g["customer_count"] = len(custs)
        if include_amount:
            g["est_amount"] = round(g["est_amount"]) if priced else None
            g["avg_unit_price"] = round(g["est_amount"] / priced, 2) if priced else None
        out.append(g)

    if group_by in ("month", "day"):
        out.sort(key=lambda g: g[group_by])
    else:
        out.sort(key=lambda g: g["qty_kg"], reverse=True)

    summary = {
        "start_date": lo,
        "end_date": hi,
        "data_until": data_until,
        "total_qty_kg": total_kg,
        "total_trips": len(rows),
        "group_count": len(out),
    }
    if include_amount:
        summary.update(
            est_total_amount=round(total_amount),
            kg_without_price=total_kg - priced_kg,
            amount_missing=[{"customer": k, "reason": v} for k, v in missing.items()][:30],
            amount_note="估計金額 = 出貨當天有效牌價 × kg，未含稅、運費、折讓",
        )
    return {"summary": summary, "groups": out[:limit]}


# ---------- 拉料（向供應商進貨，資料來自 sync_tanker.py 同步的 tanker_pickups） ----------

@mcp.tool()
def get_supplier_pickups(
    supplier: str = "",
    start_date: str = "",
    end_date: str = "",
    group_by: str = "supplier",
    section: str = "",
    limit: int = 50,
) -> dict:
    """查詢向供應商拉料（液態CO2 進貨）的數量與車數，資料為 114 年（2025）以後。
    問到「拉料」「進貨量」「向某供應商拉了多少」「每月進貨」時使用；
    要和出貨比較時，再用 get_tanker_sales 查同期出貨量。

    section 留空時統計全部，食品區與工業區重複記錄的同一車只算一次；section=食品 時列出食品區全部。

    Args:
        supplier: 供應商名稱或其中一部分，可只打一部分，留空為全部。
        start_date: 起始日期（含），YYYY-MM-DD，留空為今年 1 月 1 日。
        end_date: 結束日期（含），YYYY-MM-DD，留空為今天。
        group_by: supplier（供應商，預設）、month（每月）、day（每天）、section（工業/食品）。
        section: 工業 或 食品，留空為全部。
        limit: 最多回傳幾組，預設 50，最多 400。
    """
    if group_by not in ("supplier", "month", "day", "section"):
        raise ToolError("group_by 只能是 supplier、month、day、section")
    if section.strip() not in ("", "工業", "食品"):
        raise ToolError("section 只能是 工業 或 食品")
    today = date.today()
    try:
        lo = date.fromisoformat(start_date.strip()).isoformat() if start_date.strip() else f"{today.year}-01-01"
        hi = date.fromisoformat(end_date.strip()).isoformat() if end_date.strip() else today.isoformat()
    except ValueError:
        raise ToolError("日期格式錯誤，請使用 YYYY-MM-DD")
    limit = max(1, min(int(limit), 400))
    try:
        rows = query_db("""
            SELECT pickup_date, section, supplier, trip, qty_kg
            FROM tanker_pickups
            WHERE pickup_date BETWEEN ? AND ?
              AND (? = '' OR supplier LIKE '%' || ? || '%')
              AND (? = '' OR section = ?)
              AND (? <> '' OR in_industrial = 0)
            ORDER BY pickup_date
        """, (lo, hi, supplier.strip(), supplier.strip(), section.strip(), section.strip(),
              section.strip()))
        rng = query_db("SELECT MIN(pickup_date) AS a, MAX(pickup_date) AS b FROM tanker_pickups")[0]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            raise ToolError("資料庫還沒有拉料資料，請先執行 python sync_tanker.py")
        raise

    groups: dict[str, dict] = {}
    for r in rows:
        key = {"supplier": r["supplier"], "month": r["pickup_date"][:7],
               "day": r["pickup_date"], "section": r["section"]}[group_by]
        g = groups.setdefault(key, {group_by: key, "qty_kg": 0.0, "trucks": 0,
                                    "first_date": r["pickup_date"], "last_date": r["pickup_date"]})
        g["qty_kg"] += r["qty_kg"]
        g["trucks"] += 1
        g["last_date"] = r["pickup_date"]
    out = list(groups.values())
    if group_by in ("month", "day"):
        out.sort(key=lambda g: g[group_by])
    else:
        out.sort(key=lambda g: g["qty_kg"], reverse=True)
    return {
        "summary": {
            "start_date": lo, "end_date": hi,
            "data_range": f"{rng['a']} ~ {rng['b']}",
            "total_qty_kg": sum(r["qty_kg"] for r in rows),
            "total_trucks": len(rows),
            "note": "數量為每天實際拉料加總；原表「總噸數」列是訂單結算數，可能不同",
        },
        "groups": out[:limit],
    }


@mcp.tool()
def compare_tanker_sales(
    start_date: str = "",
    end_date: str = "",
    compare_start: str = "",
    compare_end: str = "",
    customer: str = "",
    order: str = "decrease",
    limit: int = 10,
) -> dict:
    """比較兩個期間各客戶的槽車出貨量（kg）增減，例如「今年減少最多的客戶」「和去年同期比成長最多」。
    本期預設為今年 1/1 到資料最後一天（data_until）；比較期預設為去年同一段日期，兩期天數相同才公平。
    回答時要寫出兩個期間的實際日期。

    Args:
        start_date: 本期起始日（含），YYYY-MM-DD，留空為今年 1 月 1 日。
        end_date: 本期結束日（含），留空為資料最後一天。
        compare_start: 比較期起始日，留空為本期起始日往前一年。
        compare_end: 比較期結束日，留空為本期結束日往前一年。
        customer: 只比較名稱含此關鍵字的客戶，留空為全部。
        order: decrease（減少最多排前面，預設）或 increase（增加最多排前面）。
        limit: 回傳前幾名，預設 10，最多 100。
    """
    if order not in ("decrease", "increase"):
        raise ToolError("order 只能是 decrease 或 increase")
    try:
        until = query_db("SELECT MAX(delivery_date) AS d FROM tanker_deliveries")[0]["d"]
    except sqlite3.OperationalError:
        raise ToolError("資料庫還沒有槽車出貨資料，請先執行 python sync_tanker.py")
    if not until:
        raise ToolError("沒有槽車出貨資料")

    def back_one_year(d: date) -> date:
        try:
            return d.replace(year=d.year - 1)
        except ValueError:          # 2/29
            return d.replace(year=d.year - 1, day=28)

    try:
        b_end = date.fromisoformat(end_date.strip()) if end_date.strip() else date.fromisoformat(until)
        b_start = date.fromisoformat(start_date.strip()) if start_date.strip() else date(b_end.year, 1, 1)
        a_start = date.fromisoformat(compare_start.strip()) if compare_start.strip() else back_one_year(b_start)
        a_end = date.fromisoformat(compare_end.strip()) if compare_end.strip() else back_one_year(b_end)
    except ValueError:
        raise ToolError("日期格式錯誤，請使用 YYYY-MM-DD")
    limit = max(1, min(int(limit), 100))

    def totals(lo: date, hi: date) -> dict:
        rows = query_db("""
            SELECT customer, SUM(qty_kg) AS kg, COUNT(*) AS trips
            FROM tanker_deliveries
            WHERE count_in_sales = 1 AND delivery_date BETWEEN ? AND ?
              AND (? = '' OR customer LIKE '%' || ? || '%' OR report_name LIKE '%' || ? || '%')
            GROUP BY customer
        """, (lo.isoformat(), hi.isoformat(), customer.strip(), customer.strip(), customer.strip()))
        return {r["customer"]: r for r in rows}

    a, b = totals(a_start, a_end), totals(b_start, b_end)
    out = []
    for c in set(a) | set(b):
        ka = a.get(c, {}).get("kg") or 0.0
        kb = b.get(c, {}).get("kg") or 0.0
        out.append({
            "customer": c,
            "previous_kg": ka,
            "current_kg": kb,
            "change_kg": kb - ka,
            "change_pct": round((kb - ka) / ka * 100, 1) if ka else None,
            "previous_trips": a.get(c, {}).get("trips", 0),
            "current_trips": b.get(c, {}).get("trips", 0),
        })
    out.sort(key=lambda r: r["change_kg"], reverse=(order == "increase"))
    tot_a = sum(r["previous_kg"] for r in out)
    tot_b = sum(r["current_kg"] for r in out)
    return {
        "summary": {
            "current_period": f"{b_start} ~ {b_end}",
            "previous_period": f"{a_start} ~ {a_end}",
            "data_until": until,
            "previous_total_kg": tot_a,
            "current_total_kg": tot_b,
            "total_change_kg": tot_b - tot_a,
            "total_change_pct": round((tot_b - tot_a) / tot_a * 100, 1) if tot_a else None,
            "customer_count": len(out),
        },
        "customers": out[:limit],
    }


# ---------- 訂單本子（資料來自 sync_orders.py 同步的 orders） ----------

def _norm_name(n: str) -> str:
    n = re.sub(r"^[^\W\d_]{1}-", "", n or "")          # 去掉「嘉-」「雲-」這類地區前綴
    n = re.sub(r"[\s❄️*]|現$", "", n)
    return n.replace("（", "(").replace("）", ")")


class _OrderPricer:
    """訂單客戶／品名 → 單價表的客戶與品項 → 訂單日當天的單價。"""

    def __init__(self):
        self.cache: dict[tuple, list] = {}
        self.cust_by_cat: dict[str, list[str]] = {}

    def customers(self, cat):
        if cat not in self.cust_by_cat:
            self.cust_by_cat[cat] = [r["customer"] for r in query_db(
                "SELECT DISTINCT customer FROM price_history WHERE category = ?", (cat,))]
        return self.cust_by_cat[cat]

    def match_customer(self, name, cat):
        cands = self.customers(cat)
        if name in cands:
            return name, ""
        n = _norm_name(name)
        exact = [c for c in cands if _norm_name(c) == n]
        if len(exact) == 1:
            return exact[0], ""
        part = [c for c in cands if len(n) >= 2 and (n in _norm_name(c) or _norm_name(c) in n)]
        if len(part) == 1:
            return part[0], "名稱部分相符"
        if len(part) > 1:
            return None, "單價表有多個相似客戶：" + "、".join(part[:4])
        return None, "單價表找不到此客戶"

    def rows(self, cust, cat):
        k = (cust, cat)
        if k not in self.cache:
            self.cache[k] = query_db("""
                SELECT item, effective_date, unit_price, status, unit FROM price_history
                WHERE customer = ? AND category = ? AND effective_date IS NOT NULL
                ORDER BY effective_date
            """, (cust, cat))
        return self.cache[k]

    def pick_item(self, rows, o):
        items = sorted({r["item"] for r in rows})
        spec = (o["spec"] or "").lower().replace(" ", "")
        if o["product"] == "乾冰":
            key = "3mm" if "3mm" in spec else "16mm" if "16mm" in spec else "塊" if ("塊" in spec or "分裝" in spec) else ""
            hit = [i for i in items if key and key in i.lower()]
        elif o["unit"] == "吊":
            hit = [i for i in items if "吊" in i]
        elif o["product"] == "液態氮" and o["unit"] == "L":
            hit = [i for i in items if re.search(rf"(?<!\d){int(o['qty'] or 0)}L", i)]
        else:
            size = re.search(r"(\d+(?:\.\d+)?)(kg|米)", spec)
            hit = [i for i in items if size and (size.group(1) + size.group(2)) in i.lower().replace(" ", "")
                   and "吊" not in i]
            if o["product"] == "液態氮" and o["unit"] == "桶" and not hit:
                hit = [i for i in items if "175L" in i]
        if len(hit) == 1:
            return hit[0]
        if not hit and len(items) == 1 and not (o["product"] == "液態氮" and o["unit"] == "L"):
            return items[0]                       # 以公升訂購的液氮，容量必須相同才套用
        return None

    def amount(self, o):
        """回傳 (金額或 None, 單價, 原因)。"""
        cat = o["price_category"]
        if not cat:
            return None, None, f"{o['product']}沒有對應的單價表"
        if o["qty"] is None:
            return None, None, "數量待確認"
        cust, why = self.match_customer(o["customer"], cat)
        if not cust:
            return None, None, why
        rows = self.rows(cust, cat)
        item = self.pick_item(rows, o)
        if not item:
            return None, None, f"{cust} 的{cat}有多個品項，無法判斷是哪一種"
        hit = None
        last_valid = None
        for r in rows:
            if r["item"] != item or r["effective_date"] > o["order_date"]:
                continue
            hit = r
            if r["status"] == "有效" and r["unit_price"] is not None:
                last_valid = r
        if hit is None:
            return None, None, "訂單日之前沒有單價"
        if hit["status"] == "有效":
            price = hit["unit_price"]
        elif hit["status"] == "沿用前價" and last_valid:
            price = last_valid["unit_price"]
        else:
            return None, None, f"{cust} {item} 當時狀態為「{hit['status']}」"
        if o["product"] == "液態氮" and o["unit"] == "L":
            qty = 1                                  # 「LN2*20L」= 一次 20L，對應「液態氮20L」單價
        else:
            qty = o["qty"]
        return qty * price, price, f"{cust}／{item}" + (f"（{why}）" if why else "")


@mcp.tool()
def get_orders(
    customer: str = "",
    product: str = "",
    start_date: str = "",
    end_date: str = "",
    group_by: str = "customer",
    region: str = "",
    include_amount: bool = True,
    include_internal: bool = False,
    limit: int = 30,
) -> dict:
    """查詢訂單本子（Google 試算表）的訂單量：乾冰 kg、CO2 鋼瓶支數、液態氮桶／L、氬氣、氮氣、可樂瓶等，
    並依單價表估算金額。問到「訂單」「這個月訂了多少乾冰」「誰叫最多液氮」「某客戶最近訂什麼」時使用。

    數量以 product + unit 分開加總（kg、支、桶、L 不能相加）。問「實際成交均價」用 summary.avg_unit_price（依訂單量加權）。pending_lines 是數量待確認或沒填的訂單行，不計入數量。
    預設排除廠內（自家廠區、備料）與取消的訂單。金額是估計值（牌價×數量），amount_missing 列出無法估算的原因。
    本子上有預先排好的未來日期訂單，回答時說明日期範圍。

    Args:
        customer: 客戶名稱或其中一部分，留空為全部。
        product: 產品：乾冰、CO2鋼瓶、液態氮、氬氣、氮氣、氧氣、混合氣、乙炔、可樂瓶、液態氧、液態氬…，留空為全部。
        start_date: 起始日期（含），YYYY-MM-DD，留空為本月 1 日。
        end_date: 結束日期（含），YYYY-MM-DD，留空為本月最後一天。
        group_by: customer（客戶，預設）、product（產品）、day（每天）、month（每月）、region（嘉義/高雄/水上）、detail（逐筆明細）。
        region: 嘉義、高雄、水上，留空為全部。
        include_amount: 是否估算金額，預設 true。
        include_internal: 是否包含廠內、借料、取消、不計價的訂單，預設 false。
        limit: 最多回傳幾組，預設 30，最多 300。
    """
    if group_by not in ("customer", "product", "day", "month", "region", "detail"):
        raise ToolError("group_by 只能是 customer、product、day、month、region、detail")
    today = date.today()
    try:
        lo = date.fromisoformat(start_date.strip()) if start_date.strip() else today.replace(day=1)
        if end_date.strip():
            hi = date.fromisoformat(end_date.strip())
        else:
            nxt = (today.replace(day=28) + __import__("datetime").timedelta(days=4)).replace(day=1)
            hi = nxt - __import__("datetime").timedelta(days=1)
    except ValueError:
        raise ToolError("日期格式錯誤，請使用 YYYY-MM-DD")
    limit = max(1, min(int(limit), 300))
    try:
        rows = query_db("""
            SELECT order_date, region, customer, product, price_category, spec, qty, unit, kg,
                   pending, flags, raw_text, remark
            FROM orders
            WHERE order_date BETWEEN ? AND ?
              AND (? = '' OR customer LIKE '%' || ? || '%')
              AND (? = '' OR product = ? OR product LIKE '%' || ? || '%')
              AND (? = '' OR region = ?)
            ORDER BY order_date, customer
        """, (lo.isoformat(), hi.isoformat(), customer.strip(), customer.strip(),
              product.strip(), product.strip(), product.strip(), region.strip(), region.strip()))
        rng = query_db("SELECT MIN(order_date) a, MAX(order_date) b FROM orders")[0]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            raise ToolError("資料庫還沒有訂單資料，請先執行 python sync_orders.py")
        raise

    skip_words = ("廠內", "借料", "取消", "不計價")
    pricer = _OrderPricer()
    groups: dict[str, dict] = {}
    pending, missing, details = [], {}, []
    total_amount = 0.0
    totals: dict[str, float] = {}
    totals_priced: dict[str, list] = {}
    for o in rows:
        if o["product"] in ("取消",):
            continue
        if not include_internal and any(w in (o["flags"] or "") for w in skip_words):
            continue
        if o["pending"] or o["qty"] is None:
            pending.append(f"{o['order_date']} {o['customer']}：{o['raw_text']}")
            continue
        key = {"customer": o["customer"], "product": o["product"], "day": o["order_date"],
               "month": o["order_date"][:7], "region": o["region"] or "未分區",
               "detail": f"{o['order_date']} {o['customer']}"}[group_by]
        g = groups.setdefault(key, {group_by if group_by != "detail" else "order": key,
                                    "quantities": {}, "lines": 0})
        qk = f"{o['product']}({o['unit']})"
        g["quantities"][qk] = g["quantities"].get(qk, 0) + o["qty"]
        totals[qk] = totals.get(qk, 0) + o["qty"]
        g["lines"] += 1
        if include_amount and o["product"] != "耗材":
            amt, price, why = pricer.amount(o)
            if amt is None:
                missing.setdefault(f"{o['customer']}／{o['product']}", why)
                g["lines_without_amount"] = g.get("lines_without_amount", 0) + 1
            else:
                g["est_amount"] = g.get("est_amount", 0) + amt
                total_amount += amt
                pk = g.setdefault("_priced", {})
                pk[qk] = pk.get(qk, [0.0, 0.0])
                pk[qk][0] += amt
                pk[qk][1] += o["qty"]
                tp = totals_priced.setdefault(qk, [0.0, 0.0])
                tp[0] += amt
                tp[1] += o["qty"]
        if group_by == "detail":
            g.update(spec=o["spec"], raw=o["raw_text"], region=o["region"])

    out = list(groups.values())
    for g in out:
        pk = g.pop("_priced", {})
        if pk:
            g["avg_unit_price"] = {k: round(a / q, 1) for k, (a, q) in pk.items() if q}
        if "est_amount" in g:
            g["est_amount"] = round(g["est_amount"])
        g["quantities"] = {k: round(v, 1) for k, v in g["quantities"].items()}
    if group_by in ("day", "month", "detail"):
        out.sort(key=lambda g: g[group_by if group_by != "detail" else "order"])
    else:
        out.sort(key=lambda g: (-(g.get("est_amount") or 0), -sum(g["quantities"].values())))
    summary = {
        "start_date": lo.isoformat(), "end_date": hi.isoformat(),
        "data_range": f"{rng['a']} ~ {rng['b']}",
        "total_quantities": {k: round(v, 1) for k, v in sorted(totals.items(), key=lambda x: -x[1])},
        "group_count": len(out),
        "pending_count": len(pending),
        "pending_lines": pending[:15],
    }
    if include_amount:
        priced = sum(g["lines"] - g.get("lines_without_amount", 0) for g in groups.values())
        alllines = sum(g["lines"] for g in groups.values())
        summary.update(
            est_total_amount=round(total_amount),
            lines_with_amount=f"{priced}/{alllines}",
            amount_missing_count=len(missing),
            avg_unit_price={k: round(a / q, 1) for k, (a, q) in totals_priced.items() if q},
            avg_note="平均單價＝有估計金額的訂單金額 ÷ 其數量（加權平均）；「液態氮(L)」為每公升價格",
            amount_missing=[{"item": k, "reason": v} for k, v in missing.items()][:25],
            amount_note="估計金額 = 訂單日有效牌價 × 數量，未含稅、運費、折讓；液氮以公升訂購時以同容量單價計一次",
        )
    return {"summary": summary, "groups": out[:limit]}


if __name__ == "__main__":
    mcp.run()
