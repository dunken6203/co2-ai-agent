"""指令：python -m kb start｜add-user｜set-password｜add-library｜grant｜export｜import｜evaluate"""

import argparse
import getpass
import sys
import threading
import webbrowser
import zipfile
from pathlib import Path

import uvicorn

from . import auth, transfer
from .config import load_settings
from .db import connect, init_db
from .evaluate import evaluate
from .web import create_app


def ask_password() -> str:
    password = getpass.getpass(f"密碼（至少 {auth.MIN_PASSWORD} 個字元，輸入時不會顯示）：")
    if password != getpass.getpass("再輸入一次："):
        raise ValueError("兩次輸入的密碼不同")
    return password


def start(settings, open_browser: bool) -> None:
    with connect(settings) as conn:
        has_user = conn.execute("SELECT 1 FROM users").fetchone()
    if not has_user:
        if not sys.stdin.isatty():
            raise ValueError("還沒有帳號，請先執行：python -m kb add-user <帳號> --admin")
        print("第一次使用，請建立管理員帳號。")
        username = input("帳號：")
        password = ask_password()
        with connect(settings) as conn:
            auth.create_user(conn, username, password, is_admin=True)
    url = f"http://localhost:{settings.port}"
    print(f"網站：{url}（按 Ctrl+C 結束）")
    if open_browser:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="warning")


def run(args) -> None:
    settings = load_settings()
    init_db(settings)
    if args.command == "start":
        return start(settings, not args.no_browser)
    if args.command in ("add-user", "set-password"):
        password = ask_password()
        with connect(settings) as conn:
            if args.command == "add-user":
                auth.create_user(conn, args.username, password, args.admin)
            else:
                auth.set_password(conn, args.username, password)
        return print("完成")
    with connect(settings) as conn:
        if args.command == "add-library":
            conn.execute("INSERT OR IGNORE INTO libraries (name) VALUES (?)", (args.name,))
        elif args.command == "grant":
            auth.grant(conn, args.username, args.library, args.edit)
        elif args.command == "export":
            print(f"匯出 {transfer.export_library(conn, settings, args.library, args.file)} 份文件到 {args.file}")
        else:
            user = conn.execute("SELECT * FROM users WHERE username = ? AND active = 1", (args.user,)).fetchone()
            if not user:
                raise ValueError(f"找不到帳號 {args.user}")
            if args.command == "import":
                added, skipped = transfer.import_library(conn, settings, args.file, user["username"])
                print(f"匯入 {added} 份文件，略過 {len(skipped)} 份。上雲核准需要重新設定。")
                for reason in skipped:
                    print("  略過", reason)
    if args.command == "evaluate":
        r = evaluate(settings, user, args.file, args.engine, args.output)
        line = f"共 {r['total']} 題｜找對文件 {r['found'] / r['total']:.0%}"
        if args.engine != "search":   # 只搜尋不產生答案，沒有「答對」可算
            line += f"｜答對 {r['correct'] / r['total']:.0%}"
        print(f"{line}\n逐題結果：{args.output}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m kb", description="AI 知識庫")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("start", help="啟動網站")
    p.add_argument("--no-browser", action="store_true")
    p = sub.add_parser("add-user", help="新增帳號")
    p.add_argument("username")
    p.add_argument("--admin", action="store_true")
    p = sub.add_parser("set-password", help="重設密碼")
    p.add_argument("username")
    p = sub.add_parser("add-library", help="新增知識庫")
    p.add_argument("name")
    p = sub.add_parser("grant", help="讓帳號可以使用某個知識庫")
    p.add_argument("username")
    p.add_argument("library")
    p.add_argument("--edit", action="store_true", help="可上傳與刪除")
    p = sub.add_parser("export", help="匯出一個知識庫")
    p.add_argument("library")
    p.add_argument("file", type=Path)
    p = sub.add_parser("import", help="匯入知識庫")
    p.add_argument("file", type=Path)
    p.add_argument("--user", required=True, help="記錄為上傳者的帳號")
    p = sub.add_parser("evaluate", help="跑標準問答")
    p.add_argument("file", type=Path)
    p.add_argument("--user", required=True, help="用這個帳號的權限查詢")
    p.add_argument("--engine", choices=("cloud", "local", "search"), required=True)
    p.add_argument("--output", type=Path, default=Path("eval_result.csv"))
    try:
        run(parser.parse_args())
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f"失敗：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
