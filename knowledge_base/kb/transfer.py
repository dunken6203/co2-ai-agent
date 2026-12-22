"""搬移知識庫：匯出成一個 zip，再到另一台（例如公司 NAS）匯入。

匯入時會重新切段與建立索引，並清除「已核准上雲」，由新環境的管理員重新核准。
"""

import hashlib
import json
import zipfile
from pathlib import Path

from .config import Settings
from .ingest import IngestError, Meta, add_document

FORMAT = 1
FIELDS = ("title", "filename", "sha256", "doc_type", "customer_id", "equipment_id", "updated_on", "confidentiality")


def export_library(conn, settings: Settings, library: str, target: Path) -> int:
    rows = conn.execute(
        "SELECT d.* FROM documents d JOIN libraries l ON l.id = d.library_id WHERE l.name = ? ORDER BY d.created_at",
        (library,),
    ).fetchall()
    if not rows:
        raise ValueError(f"知識庫「{library}」不存在或沒有文件")
    manifest = {"format": FORMAT, "library": library, "documents": [{k: r[k] for k in FIELDS} for r in rows]}
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for row in rows:
            archive.write(settings.files_dir / row["id"], f"files/{row['sha256']}")
    return len(rows)


def import_library(conn, settings: Settings, source: Path, username: str) -> tuple[int, list[str]]:
    """回傳 (匯入份數, 略過的原因)。"""
    added, skipped = 0, []
    with zipfile.ZipFile(source) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        if manifest.get("format") != FORMAT:
            raise ValueError("匯出檔版本不相容")
        conn.execute("INSERT OR IGNORE INTO libraries (name) VALUES (?)", (manifest["library"],))
        library_id = conn.execute("SELECT id FROM libraries WHERE name = ?", (manifest["library"],)).fetchone()["id"]
        for item in manifest["documents"]:
            data = archive.read(f"files/{item['sha256']}")
            if hashlib.sha256(data).hexdigest() != item["sha256"]:
                skipped.append(f"{item['title']}：檔案內容與紀錄不符")
                continue
            try:
                meta = Meta(**{k: item[k] for k in FIELDS if k not in ("filename", "sha256")})
                add_document(conn, settings, library_id, item["filename"], data, meta, username)
                added += 1
            except IngestError as exc:
                skipped.append(f"{item['title']}：{exc}")
    return added, skipped
