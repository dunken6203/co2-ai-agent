"""讀取文件、切段、寫入知識庫。"""

import hashlib
import io
import re
import uuid
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import PurePath

from docx import Document as open_docx
from docx.table import Table
from pypdf import PdfReader

from .config import Settings
from .search import tokenize

SUFFIXES = (".pdf", ".docx", ".md", ".txt")
DOC_TYPES = ("設備手冊", "維修紀錄", "工程案例", "客戶特殊要求", "筆記", "其他")
CHUNK_CHARS = 600
OVERLAP_CHARS = 80
MAX_DOCX_UNPACKED = 300 * 1024 * 1024


class IngestError(ValueError):
    """可以直接顯示給使用者的錯誤。"""


@dataclass
class Meta:
    title: str
    doc_type: str
    updated_on: str
    customer_id: str = ""
    equipment_id: str = ""
    confidentiality: str = "一般"

    def __post_init__(self):
        self.title = self.title.strip()
        self.customer_id = self.customer_id.strip().upper()
        self.equipment_id = self.equipment_id.strip().upper()
        if not self.title:
            raise IngestError("請填文件名稱")
        if self.doc_type not in DOC_TYPES:
            raise IngestError("文件類型不正確")
        if self.confidentiality not in ("一般", "機密"):
            raise IngestError("機密等級只能是一般或機密")
        try:
            self.updated_on = date.fromisoformat(self.updated_on).isoformat()
        except ValueError:
            raise IngestError("更新日期格式應為 YYYY-MM-DD") from None


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise IngestError("無法判斷文字編碼，請另存成 UTF-8 再上傳")


def _markdown_sections(text: str) -> list[tuple[None, str, str]]:
    parts, title, lines = [], "", []
    for line in text.splitlines():
        heading = re.match(r"#{1,6}\s+(.+)", line)
        if heading:
            parts.append((None, title, "\n".join(lines)))
            title, lines = heading.group(1).strip(), []
        lines.append(line)
    parts.append((None, title, "\n".join(lines)))
    return parts


def _docx_sections(data: bytes) -> list[tuple[None, str, str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(i.file_size for i in archive.infolist()) > MAX_DOCX_UNPACKED:
            raise IngestError("Word 檔解壓縮後太大")
    parts, title, lines = [], "", []
    for item in open_docx(io.BytesIO(data)).iter_inner_content():
        if isinstance(item, Table):
            lines += [" | ".join(c.text.strip() for c in row.cells) for row in item.rows]
            continue
        if item.style is not None and item.style.name.startswith("Heading") and item.text.strip():
            parts.append((None, title, "\n".join(lines)))
            title, lines = item.text.strip(), []
        lines.append(item.text)
    parts.append((None, title, "\n".join(lines)))
    return parts


def extract(filename: str, data: bytes) -> list[tuple[int | None, str, str]]:
    """回傳 (頁碼, 章節, 文字)。PDF 有頁碼；其他格式用章節標題當出處。"""
    suffix = PurePath(filename).suffix.lower()
    if suffix not in SUFFIXES:
        raise IngestError("只支援 PDF、Word（.docx）、Markdown 和純文字")
    try:
        if suffix == ".pdf":
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted and not reader.decrypt(""):
                raise IngestError("PDF 有密碼保護，請先解除")
            parts = [(n, "", page.extract_text() or "") for n, page in enumerate(reader.pages, 1)]
        elif suffix == ".docx":
            parts = _docx_sections(data)
        elif suffix == ".md":
            parts = _markdown_sections(_decode(data))
        else:
            parts = [(None, "", _decode(data))]
    except IngestError:
        raise
    except Exception as exc:
        raise IngestError(f"檔案讀取失敗，可能已損壞（{type(exc).__name__}）") from exc
    parts = [(p, s, t.replace("\x00", "").strip()) for p, s, t in parts]
    parts = [part for part in parts if part[2]]
    if not parts:
        raise IngestError("讀不到文字。若是掃描檔，請先做 OCR 再上傳")
    return parts


def split_text(text: str) -> list[str]:
    """切成約 600 字一段，盡量斷在換行或句號，前後重疊一點避免切斷答案。"""
    chunks, start = [], 0
    while start < len(text):
        end = min(start + CHUNK_CHARS, len(text))
        if end < len(text):
            breaks = [m.end() for m in re.finditer(r"\n|[。！？；]|[.!?]\s", text[start:end])]
            if breaks and breaks[-1] > CHUNK_CHARS // 2:
                end = start + breaks[-1]
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(text):
            break
        start = end - OVERLAP_CHARS
    return chunks


def add_document(conn, settings: Settings, library_id: int, filename: str, data: bytes,
                 meta: Meta, username: str) -> str:
    filename = PurePath(filename.replace("\\", "/")).name
    parts = extract(filename, data)
    digest = hashlib.sha256(data).hexdigest()
    if conn.execute("SELECT 1 FROM documents WHERE library_id = ? AND sha256 = ?",
                    (library_id, digest)).fetchone():
        raise IngestError("這個知識庫已經有同一份檔案")
    doc_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO documents (id, library_id, title, filename, sha256, doc_type, customer_id,"
        " equipment_id, updated_on, confidentiality, uploaded_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (doc_id, library_id, meta.title, filename, digest, meta.doc_type, meta.customer_id,
         meta.equipment_id, meta.updated_on, meta.confidentiality, username),
    )
    for page, section, text in parts:
        for chunk in split_text(text):
            row_id = conn.execute(
                "INSERT INTO chunks (document_id, page, section, text) VALUES (?,?,?,?)",
                (doc_id, page, section, chunk),
            ).lastrowid
            # 標題與設備編號一起索引，問「A 設備的…」才找得到
            indexed = f"{meta.title} {meta.equipment_id} {section} {chunk}"
            conn.execute("INSERT INTO chunks_fts (rowid, tokens) VALUES (?, ?)",
                         (row_id, " ".join(tokenize(indexed))))
    (settings.files_dir / doc_id).write_bytes(data)
    return doc_id
