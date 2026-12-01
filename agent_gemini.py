
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

API_KEY = os.getenv("GEMINI_API_KEY")
MODEL = "gemini-2.5-flash"

GEMINI_TIMEOUT = 90     # 秒：Gemini 超過這個時間沒回應就放棄這一題
TOOL_TIMEOUT = 30       # 秒：單一 MCP 工具執行上限
MAX_STEPS = 8           # 一題最多呼叫幾輪工具
KEEP_TURNS = 10         # 記住最近幾輪問答
STALL_WORDS = ("請稍候", "請稍等", "稍候", "我正在查詢", "正在查詢", "我將查詢", "我會查詢", "讓我查詢")
DEBUG = os.getenv("AGENT_DEBUG") == "1"   # 設 AGENT_DEBUG=1 才顯示詳細除錯資訊

if not API_KEY:
    raise RuntimeError("找不到 GEMINI_API_KEY")


def system_instruction(plain_text: bool = False) -> str:
    today = date.today()
    extra = (
        "你的回答會顯示在 LINE 聊天室：不要使用 Markdown（不要用 **、#、表格），用簡短的條列與換行，盡量控制在 800 字以內。"
        if plain_text else ""
    )
    return extra + (
        f"今天是 {today.isoformat()}（民國 {today.year - 1911} 年）。"
        "你是冷研科技的銷售分析助理。"
        "涉及銷售數據時必須查詢 MCP 工具。"
        "不得捏造數據；所有數字只能來自工具回傳結果。"
        "工具查無資料時，直接說查無資料，不要推測。"
        "使用者說的相對日期（今年、去年、這一年來、上個月、去年12/1到現在…）請依今天日期自行換算成 YYYY-MM-DD 後直接查詢，不要反問；"
        "「這一年來」指今天往前 12 個月。回答時寫出實際查詢的日期區間。"
        "使用者的問題可能延續前面的對話（例如只說日期或品項），請沿用前文提到的客戶與產品。"
        "詢問客戶單價時使用 get_current_price，回答要附上單位與生效日期；"
        "詢問價格變化或歷史時使用 get_price_history；"
        "needs_review 為 true 時要提醒「原始資料需人工確認」；"
        "有 scheduled_date 時要說明預定調價；狀態不是「有效」時不可報出單價，只能說明狀態與最後一次報價。"
        "客戶名稱查到多家時，列出名稱請使用者確認。"
        "比較多位客戶的價格（最高、最低、排名、平均）時使用 rank_current_prices，"
        "回答要說明比較範圍：單位、品項、排除了幾筆超過期限沒更新的舊價格。"
        "槽車出貨量、銷量、出貨金額的問題使用 get_tanker_sales（工具名稱的槽車即液態CO2 槽車）；"
        "回答出貨量要寫單位 kg（可換算成公噸），金額一律稱為「估計金額」並說明是牌價×kg、未含稅運費折讓；"
        "有 amount_missing 時要列出哪些客戶無法估算金額及原因；問到本月或最近時，說明資料只到 data_until。"
        "向供應商拉料（進貨）的問題使用 get_supplier_pickups；進貨與出貨比較時兩個工具都要查同一期間，並說明資料涵蓋的期間。"
        "比較兩個期間（減少最多、成長最多、和去年同期比）使用 compare_tanker_sales。"
        "問「均價／平均單價」時：牌價平均用 rank_current_prices（updated_within_months=0），依規格（例如液氮 175L、35L、10L）分開回答並附每公升均價；"
        "若問的是實際訂單的平均成交價，用 get_orders 的 avg_unit_price；問法不明確時兩種都簡短列出並說明差別。"
        "訂單本子（乾冰、CO2 鋼瓶、液氮、氬氣、氮氣、可樂瓶等的訂單量）使用 get_orders；"
        "不同單位（kg、支、桶、L）分開列出不可相加；要說明有幾筆待確認未計入，金額稱為估計金額並說明涵蓋幾成訂單。"
        "需要資料時一定要在同一次回覆中直接呼叫工具，可以一次呼叫多個工具；"
        "絕對不要回覆「請稍候」「我正在查詢」之類的話卻不呼叫工具。"
        "使用繁體中文回答。"
    )


def build_tools(tools):
    # 將 MCP 工具定義轉成 Gemini 工具
    declarations = [
        types.FunctionDeclaration(
            name=tool.name,
            description=tool.description or "",
            parameters_json_schema=tool.input_schema,
        )
        for tool in tools
    ]
    return [types.Tool(function_declarations=declarations)]


async def call_mcp(session, call):
    args = dict(call.args or {})
    print(f"  [查詢] {call.name} {json.dumps(args, ensure_ascii=False)}")
    try:
        result = await asyncio.wait_for(
            session.call_tool(call.name, arguments=args),
            timeout=TOOL_TIMEOUT,
        )
        if result.is_error:
            output = {"error": [getattr(i, "text", str(i)) for i in result.content]}
        elif result.structured_content is not None:
            output = result.structured_content
        else:
            output = {"content": [getattr(i, "text", str(i)) for i in result.content]}
    except asyncio.TimeoutError:
        output = {"error": f"工具執行超過 {TOOL_TIMEOUT} 秒"}
    except Exception as exc:
        output = {"error": f"{type(exc).__name__}: {exc}"}

    if DEBUG:
        print(json.dumps(output, ensure_ascii=False, indent=2)[:3000])
    elif "error" in output:
        print(f"  [工具錯誤] {output['error']}")

    return types.Part.from_function_response(
        name=call.name,
        response={"result": output},
    )


async def ask_agent(client, session, question, gemini_tools, history, plain_text=False, verbose=True):
    """回傳 AI 的回答文字。history：先前每一輪問答的 Content 清單（每輪一個 list），會被更新。"""
    turn = [types.Content(role="user", parts=[types.Part.from_text(text=question)])]
    config = types.GenerateContentConfig(
        system_instruction=system_instruction(plain_text),
        tools=gemini_tools,
        temperature=0,
    )

    nudged = False
    for step in range(MAX_STEPS):
        contents = [c for past in history for c in past] + turn
        if verbose:
            print("  （AI 思考中…）" if step == 0 else "  （整理查詢結果…）")
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=MODEL, contents=contents, config=config,
                ),
                timeout=GEMINI_TIMEOUT,
            )
        except asyncio.TimeoutError:
            return f"Gemini 超過 {GEMINI_TIMEOUT} 秒沒有回應，請再問一次。"

        if not response.candidates or response.candidates[0].content is None:
            return "Gemini 沒有回傳內容，請換個說法再問一次。"

        content = response.candidates[0].content
        turn.append(content)
        calls = [p.function_call for p in (content.parts or []) if p.function_call]

        if not calls:
            if DEBUG:
                print("finish_reason:", response.candidates[0].finish_reason)
            text = response.text or "（AI 沒有產生文字回答）"
            if not nudged and step + 1 < MAX_STEPS and any(w in text for w in STALL_WORDS):
                # AI 說要去查卻沒有呼叫工具：請它直接查完再回答
                nudged = True
                turn.append(types.Content(role="user", parts=[types.Part.from_text(
                    text="請現在就呼叫需要的工具查詢，查完後直接給出完整答案。")]))
                continue
            history.append(turn)
            del history[:-KEEP_TURNS]
            return text

        parts = [await call_mcp(session, call) for call in calls]
        turn.append(types.Content(role="user", parts=parts))

    return f"查詢步驟超過 {MAX_STEPS} 次仍未完成，請把問題拆小一點再問。"


async def main():
    client = genai.Client(
        api_key=API_KEY,
        http_options=types.HttpOptions(api_version="v1beta"),
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(BASE_DIR / "mcp_server.py")],
        cwd=str(BASE_DIR),
    )

    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                gemini_tools = build_tools(tools)

                print(f"MCP 連線成功！共 {len(tools)} 個工具")
                print("\nAI Agent 已啟動")
                print("輸入 exit 結束，輸入 new 開始新話題（清除對話記憶）\n")

                history = []
                while True:
                    question = (await asyncio.to_thread(input, "你：")).strip()

                    if question.lower() in ("exit", "quit"):
                        break
                    if question.lower() in ("new", "reset"):
                        history.clear()
                        print("已清除對話記憶。\n")
                        continue
                    if not question:
                        continue

                    try:
                        answer = await ask_agent(client, session, question, gemini_tools, history)
                        print(f"\nAI：{answer}\n")
                    except Exception as exc:
                        print(f"查詢失敗：{type(exc).__name__}: {exc}\n")
    finally:
        await client.aio.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n已結束。")
