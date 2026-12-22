"""帳號、登入與分庫權限。"""

import hashlib
import hmac
import secrets
import time

SESSION_SECONDS = 12 * 3600
MIN_PASSWORD = 10


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"密碼至少要 {MIN_PASSWORD} 個字元")
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${_scrypt(password, salt).hex()}"


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


_DUMMY_HASH = hash_password("not-a-real-password")


def verify_password(password: str, stored: str) -> bool:
    salt, expected = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(expected))


def create_user(conn, username: str, password: str, is_admin: bool = False) -> int:
    username = username.strip()
    if not username:
        raise ValueError("帳號不可空白")
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        raise ValueError(f"帳號 {username} 已存在")
    return conn.execute(
        "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, ?)",
        (username, hash_password(password), int(is_admin)),
    ).lastrowid


def set_password(conn, username: str, password: str) -> None:
    """改密碼，並讓這個帳號的所有登入立即失效。"""
    row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if not row:
        raise ValueError(f"找不到帳號 {username}")
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"]))
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))


def grant(conn, username: str, library: str, can_edit: bool) -> None:
    user = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    lib = conn.execute("SELECT id FROM libraries WHERE name = ?", (library,)).fetchone()
    if not user or not lib:
        raise ValueError("找不到帳號或知識庫")
    conn.execute(
        "INSERT INTO library_access VALUES (?, ?, ?) "
        "ON CONFLICT DO UPDATE SET can_edit = excluded.can_edit",
        (user["id"], lib["id"], int(can_edit)),
    )


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(conn, username: str, password: str) -> str | None:
    """成功回傳 session token。資料庫只存 token 的雜湊。"""
    user = conn.execute("SELECT * FROM users WHERE username = ? AND active = 1", (username,)).fetchone()
    # 帳號不存在也做一次雜湊，避免從回應時間猜出帳號
    ok = verify_password(password, user["password_hash"] if user else _DUMMY_HASH)
    if not user or not ok:
        return None
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (_token_hash(token), user["id"], now + SESSION_SECONDS))
    return token


def logout(conn, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def user_for_token(conn, token: str | None):
    if not token:
        return None
    return conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1",
        (_token_hash(token), int(time.time())),
    ).fetchone()


def libraries_for(conn, user) -> dict[int, dict]:
    """這位使用者看得到的知識庫。所有查詢都必須先經過這裡。"""
    if user["is_admin"]:
        rows = conn.execute("SELECT id, name, 1 AS can_edit FROM libraries ORDER BY id")
    else:
        rows = conn.execute(
            "SELECT l.id, l.name, a.can_edit FROM libraries l "
            "JOIN library_access a ON a.library_id = l.id WHERE a.user_id = ? ORDER BY l.id",
            (user["id"],),
        )
    return {r["id"]: {"id": r["id"], "name": r["name"], "can_edit": bool(r["can_edit"])} for r in rows}
