"""關鍵字搜尋（BM25）。權限與上雲限制都寫在 SQL 條件裡，先篩選再排序。

中文以相鄰兩字為單位建立索引，不需要斷詞套件。之後若要加向量搜尋，
只要換掉這個檔案的 search()，呼叫端不用改。
"""

import re

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
_RUNS = re.compile(rf"[{_CJK}]+|[a-z0-9]+(?:[-_./][a-z0-9]+)*")
_STOP = re.compile(r"請問|什麼|甚麼|怎麼|如何|為何|為什麼|多少|哪些|哪個|是否|可以|應該|需要|一下|[的了嗎呢是在有和與或請要會]")


def tokenize(text: str) -> list[str]:
    out = []
    for run in _RUNS.findall(text.lower()):
        if re.match(rf"[{_CJK}]", run):
            out += [run[i:i + 2] for i in range(len(run) - 1)] or [run]
        else:
            parts = re.split(r"[-_./]", run)
            out += parts
            if len(parts) > 1:
                out.append("".join(parts))   # R-744 也能用 R744 查到
    return out


def search(conn, query: str, library_ids: list[int], cloud_only: bool,
           customer_id: str = "", equipment_id: str = "", limit: int = 8) -> list[dict]:
    """library_ids 必須是使用者有權限的庫；cloud_only 時只找一般且已核准上雲的文件。"""
    tokens = list(dict.fromkeys(tokenize(_STOP.sub(" ", query))))[:80]
    if not tokens or not library_ids:
        return []
    where = [f"d.library_id IN ({','.join('?' * len(library_ids))})"]
    args: list = [" OR ".join(f'"{t}"' for t in tokens), *library_ids]
    if cloud_only:
        where.append("d.confidentiality = '一般' AND d.cloud_approved_by IS NOT NULL")
    if customer_id.strip():
        where.append("d.customer_id = ?")
        args.append(customer_id.strip().upper())
    if equipment_id.strip():
        where.append("d.equipment_id = ?")
        args.append(equipment_id.strip().upper())
    rows = conn.execute(
        "SELECT c.id AS chunk_id, c.page, c.section, c.text, d.id AS document_id, d.title, d.filename,"
        " d.customer_id, d.equipment_id, d.updated_on, d.confidentiality, l.name AS library"
        " FROM chunks_fts f JOIN chunks c ON c.id = f.rowid"
        " JOIN documents d ON d.id = c.document_id JOIN libraries l ON l.id = d.library_id"
        f" WHERE chunks_fts MATCH ? AND {' AND '.join(where)}"
        " ORDER BY bm25(chunks_fts) LIMIT ?",
        (*args, limit),
    )
    return [dict(r) for r in rows]
