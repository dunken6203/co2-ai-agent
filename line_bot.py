"""LINE 查價機器人：接收 LINE 訊息 → 交給 AI 助理（Gemini + MCP）→ 回覆。

啟動：python line_bot.py
需要在 .env 設定：
  LINE_CHANNEL_SECRET        LINE Developers > Basic settings > Channel secret
  LINE_CHANNEL_ACCESS_TOKEN  LINE Developers > Messaging API > Channel access token
  LINE_ALLOWED_USER_IDS      允許查詢的 LINE userId，多個用逗號分隔（先留空，傳「我的ID」給機器人取得）
  LINE_BOT_PORT              選填，預設 8000
  LINE_BOT_HOST              選填，預設 127.0.0.1；在 Docker 內執行要設 0.0.0.0
  LINE_ADMIN_USER_ID         選填，價格表自動同步失敗時通知這個人
  AUTO_SYNC_PRICES           選填，預設 1：價格表、槽車日報表或客戶對照表存檔後自動同步
  TANKER_EXCEL_DIR           選填，槽車日報表所在資料夾，預設 tanker_excel

安全設計：
  - 驗證 X-Line-Signature，不是 LINE 送來的請求一律拒絕
  - 只回應一對一聊天；群組、多人聊天室的訊息一律不處理（避免價格外流到群組）
  - 只回答 LINE_ALLOWED_USER_IDS 名單內的人
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import sys
import time
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from google import genai
from google.genai import types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import agent_gemini as agent

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "")
ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
ALLOWED = {u.strip() for u in os.getenv("LINE_ALLOWED_USER_IDS", "").split(",") if u.strip()}
PORT = int(os.getenv("LINE_BOT_PORT", "8000"))
HOST = os.getenv("LINE_BOT_HOST", "127.0.0.1")
ADMIN = os.getenv("LINE_ADMIN_USER_ID", "").strip()
AUTO_SYNC = os.getenv("AUTO_SYNC_PRICES", "1") == "1"
PRICE_EXCEL = BASE_DIR / "price_excel" / "乾冰CO2單價.xlsx"
SYNC_CHECK_SECONDS = 30   # 多久檢查一次 Excel 是否被修改
SYNC_SETTLE_SECONDS = 10  # 檔案停止變動多久後才同步（避免存檔到一半）

if not CHANNEL_SECRET or not ACCESS_TOKEN:
    raise RuntimeError("請在 .env 設定 LINE_CHANNEL_SECRET 與 LINE_CHANNEL_ACCESS_TOKEN")

LINE_API = "https://api.line.me/v2/bot"
MAX_TEXT = 4900          # LINE 單則文字上限 5000 字
RESET_WORDS = {"new", "reset", "清除", "新話題"}
# 「說明」的範例問題；可在 .env 用 HELP_EXAMPLES 換成實際客戶名稱（以 | 分隔）
_DEFAULT_EXAMPLES = (
    "某客戶的液態CO2 現在多少？|誰的乾冰單價最高？|某客戶乾冰這一年來的價格變化|"
    "某客戶 10 月槽車出了多少？估計多少錢？|今年槽車出貨量前五名的客戶|"
    "這個月誰訂最多乾冰？|某客戶這個月訂了幾桶液氮？|哪位業務銷售金額最高？"
)
HELP_TEXT = (
    "冷研查價助理可以問：\n"
    + "".join(f"・{q.strip()}\n" for q in os.getenv("HELP_EXAMPLES", _DEFAULT_EXAMPLES).split("|") if q.strip())
    + "輸入「新話題」清除前面的對話。"
)

state = {}                                  # client / session / tools / http
histories: dict[str, list] = {}             # 每位使用者各自的對話記憶
user_locks: dict[str, asyncio.Lock] = {}    # 同一人的問題依序處理


def log(*args):
    print(datetime.now().strftime("%m-%d %H:%M:%S"), *args, flush=True)


def valid_signature(body: bytes, signature: str) -> bool:
    digest = hmac.new(CHANNEL_SECRET.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature or "")


async def line_post(path: str, payload: dict) -> httpx.Response:
    return await state["http"].post(
        f"{LINE_API}{path}",
        json=payload,
        headers={"Authorization": f"Bearer {ACCESS_TOKEN}"},
    )


async def send_text(reply_token: str, user_id: str, text: str):
    """先用 reply（免費）；回覆權杖失效時改用 push（會計入每月訊息則數）。"""
    msg = [{"type": "text", "text": text[:MAX_TEXT]}]
    r = await line_post("/message/reply", {"replyToken": reply_token, "messages": msg})
    if r.status_code == 200:
        return
    log("reply 失敗，改用 push：", r.status_code, r.text[:200])
    r = await line_post("/message/push", {"to": user_id, "messages": msg})
    if r.status_code != 200:
        log("push 也失敗：", r.status_code, r.text[:200])


async def handle_event(event: dict):
    if event.get("type") != "message" or event.get("message", {}).get("type") != "text":
        return
    source = event.get("source", {})
    if source.get("type") != "user":
        return  # 群組／聊天室一律不回應

    user_id = source.get("userId", "")
    text = event["message"]["text"].strip()
    reply_token = event["replyToken"]

    if text in ("我的ID", "我的id", "myid"):
        await send_text(reply_token, user_id, f"你的 LINE userId：\n{user_id}")
        return
    if user_id not in ALLOWED:
        log("未授權使用者：", user_id)
        await send_text(reply_token, user_id,
                        "你尚未取得查詢權限，請把下面這串 ID 交給管理員：\n" + user_id)
        return
    if text in ("help", "說明", "?", "？"):
        await send_text(reply_token, user_id, HELP_TEXT)
        return
    if text.lower() in RESET_WORDS:
        histories.pop(user_id, None)
        await send_text(reply_token, user_id, "已清除對話記憶，可以問新的問題了。")
        return

    # 顯示「輸入中」動畫（最多 60 秒）
    await line_post("/chat/loading/start", {"chatId": user_id, "loadingSeconds": 60})

    lock = user_locks.setdefault(user_id, asyncio.Lock())
    async with lock:
        log(f"[{user_id[-6:]}] 問：{text}")
        try:
            answer = await agent.ask_agent(
                state["client"], state["session"], text, state["tools"],
                histories.setdefault(user_id, []),
                plain_text=True, verbose=False,
            )
        except Exception as exc:
            log("AI 錯誤：", type(exc).__name__, exc)
            answer = "查詢時發生錯誤，請稍後再試。"
        log(f"[{user_id[-6:]}] 答：{answer[:80]}…")
        await send_text(reply_token, user_id, answer)


TANKER_DIR = Path(os.getenv("TANKER_EXCEL_DIR", BASE_DIR / "tanker_excel"))
TANKER_MAP = BASE_DIR / "price_excel" / "槽車客戶對照.xlsx"


def sig_price():
    # price_excel 內所有價格表（乾冰CO2單價、其他氣體單價…），不含槽車客戶對照表
    files = sorted(p for p in PRICE_EXCEL.parent.glob("*.xlsx")
                   if not p.name.startswith("~$") and p.name != "槽車客戶對照.xlsx")
    return tuple((p.name, p.stat().st_mtime) for p in files) or None


def sig_tanker():
    if not TANKER_DIR.is_dir():
        return None
    files = sorted(p for p in TANKER_DIR.rglob("*.xlsx") if not p.name.startswith("~$"))
    if not files:
        return None
    sig = tuple((str(p), p.stat().st_mtime) for p in files)
    return sig + ((TANKER_MAP.stat().st_mtime,) if TANKER_MAP.is_file() else ())


ORDER_SYNC_MINUTES = max(1, int(os.getenv("ORDER_SYNC_MINUTES", "10")))
ORDER_EXCEL_DIR = Path(os.getenv("ORDER_EXCEL_DIR", BASE_DIR / "order_excel"))


def sig_orders():
    """訂單本子在 Google 上，沒有檔案時間可看：每 ORDER_SYNC_MINUTES 分鐘同步一次
    （sync_orders.py 會再依雲端修改時間跳過沒變的月份）。"""
    sa = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
    google = sa and Path(sa).is_file() and (
        os.getenv("ORDER_DRIVE_FOLDER_ID") or os.getenv("ORDER_SHEET_IDS"))
    files = sorted(ORDER_EXCEL_DIR.glob("*.xlsx")) if ORDER_EXCEL_DIR.is_dir() else []
    if not google and not files:
        return None
    bucket = int(time.time() // (ORDER_SYNC_MINUTES * 60)) if google else 0
    return (bucket,) + tuple((p.name, p.stat().st_mtime) for p in files)


# （名稱, 取得檔案狀態的函式, 同步程式）——依序檢查，價格表先同步
WATCHES = [
    ("價格表", sig_price, "sync_prices.py"),
    ("槽車日報表", sig_tanker, "sync_tanker.py"),
    ("訂單本子", sig_orders, "sync_orders.py"),
]


async def run_sync(label: str, script: str) -> bool:
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(BASE_DIR / script),
        cwd=str(BASE_DIR),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out = (await proc.communicate())[0].decode("utf-8", errors="replace").strip()
    ok = proc.returncode == 0
    log(f"{label}同步" + ("完成" if ok else "失敗") + "：", out.splitlines()[-1] if out else "")
    if not ok:
        log(out[-1500:])
        if ADMIN:
            await line_post("/message/push", {"to": ADMIN, "messages": [{
                "type": "text",
                "text": (f"{label}自動同步失敗，資料庫仍是上一版。\n" + out[-1500:])[:MAX_TEXT],
            }]})
    return ok


async def auto_sync_loop():
    """偵測價格表、槽車日報表或對照表被修改並存檔後，自動匯入資料庫。"""
    last = {label: None for label, _, _ in WATCHES}
    first = True
    while True:
        for label, sig_fn, script in WATCHES:
            try:
                sig = sig_fn()
                if sig is None or sig == last[label]:
                    continue
                await asyncio.sleep(SYNC_SETTLE_SECONDS)
                if sig_fn() != sig:          # 還在存檔中，下一輪再看
                    continue
                if not first:
                    log(f"偵測到{label}已更新，開始同步")
                await run_sync(label, script)
                last[label] = sig
            except Exception as exc:
                log(f"{label}自動同步檢查錯誤：", type(exc).__name__, exc)
        first = False
        await asyncio.sleep(SYNC_CHECK_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with AsyncExitStack() as stack:
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(BASE_DIR / "mcp_server.py")],
            cwd=str(BASE_DIR),
        )
        read, write = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        tools = (await session.list_tools()).tools

        state["session"] = session
        state["tools"] = agent.build_tools(tools)
        state["client"] = genai.Client(
            api_key=agent.API_KEY,
            http_options=types.HttpOptions(api_version="v1beta"),
        )
        state["http"] = await stack.enter_async_context(httpx.AsyncClient(timeout=15))
        log(f"MCP 連線成功，{len(tools)} 個工具；授權使用者 {len(ALLOWED)} 位")
        log(f"Webhook 位址：http://{HOST}:{PORT}/callback")
        sync_task = asyncio.create_task(auto_sync_loop()) if AUTO_SYNC else None
        if AUTO_SYNC:
            log("已啟用自動同步：價格表、槽車日報表、訂單本子")
        yield
        if sync_task:
            sync_task.cancel()
        await state["client"].aio.aclose()


app = FastAPI(lifespan=lifespan)
background_tasks = set()


@app.get("/")
async def health():
    return {"status": "ok"}


@app.post("/callback")
async def callback(request: Request):
    body = await request.body()
    if not valid_signature(body, request.headers.get("X-Line-Signature", "")):
        raise HTTPException(status_code=400, detail="invalid signature")

    # 先回 200 給 LINE，AI 在背景處理（避免 LINE 等太久判定失敗）
    for event in json.loads(body).get("events", []):
        task = asyncio.create_task(handle_event(event))
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)
    return "OK"


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
