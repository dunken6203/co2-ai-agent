"""SQLite 資料表與連線。"""

import sqlite3
from contextlib import contextmanager

from .config import Settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS libraries (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);
-- 管理員可看全部；其他人必須在這裡有一筆才看得到該庫
CREATE TABLE IF NOT EXISTS library_access (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    can_edit INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, library_id)
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    library_id INTEGER NOT NULL REFERENCES libraries(id),
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    customer_id TEXT NOT NULL DEFAULT '',
    equipment_id TEXT NOT NULL DEFAULT '',
    updated_on TEXT NOT NULL,
    confidentiality TEXT NOT NULL CHECK (confidentiality IN ('一般', '機密')),
    cloud_approved_by TEXT,
    cloud_approved_at TEXT,
    uploaded_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (library_id, sha256),
    -- 機密文件在資料庫層就不可能被標成可上雲
    CHECK (confidentiality = '一般' OR cloud_approved_by IS NULL)
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page INTEGER,
    section TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(document_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(tokens);
CREATE TRIGGER IF NOT EXISTS chunks_delete AFTER DELETE ON chunks BEGIN
    DELETE FROM chunks_fts WHERE rowid = old.id;
END;
CREATE TABLE IF NOT EXISTS query_log (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    username TEXT NOT NULL,
    engine TEXT NOT NULL,
    question TEXT NOT NULL,
    status TEXT NOT NULL,
    answer TEXT NOT NULL,
    document_ids TEXT NOT NULL,
    elapsed_ms INTEGER NOT NULL
);
"""


@contextmanager
def connect(settings: Settings):
    """開一個連線；正常結束就提交，出錯就整批還原。"""
    conn = sqlite3.connect(settings.db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db(settings: Settings) -> None:
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    with connect(settings) as conn:
        conn.executescript(SCHEMA)
        if not conn.execute("SELECT 1 FROM libraries").fetchone():
            conn.executemany("INSERT INTO libraries (name) VALUES (?)",
                             [("設備手冊",), ("維修紀錄",), ("工程案例",), ("個人筆記",)])
