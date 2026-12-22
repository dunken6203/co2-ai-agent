# AI 查價助手（co2-ai-agent）

以 Google Gemini 搭配 MCP（Model Context Protocol）工具呼叫，讓業務在 LINE 用中文直接查詢客戶單價、槽車出貨、拉料與訂單資料的對話式查詢系統。

> 個人自主開發作品，應用於工業氣體公司（液態 CO2、乾冰、鋼瓶氣體）的業務資料查詢。
> 本 repo 只含程式碼，不含任何公司資料、客戶名稱、價格或金鑰；這些都放在 `.env` 與被 `.gitignore` 排除的資料夾中。

![系統架構](docs/architecture.png)

## 特色

- **數字只來自工具**：模型不得自行推估，所有單價、數量、金額都來自 MCP 工具查詢；資料庫以唯讀模式開啟。
- **12 個查詢工具**：價格（目前單價、調價歷史、排名與平均價）、槽車出貨（期間統計、兩期比較）、拉料、訂單、銷售統計。
- **正確性設計**：不同單位分開加總、平均價依規格分組並附每公升單價、跨年比較自動對齊同期、回答附資料截止日與金額涵蓋率。
- **資料整理**：歷年寬表價格 Excel 轉為「客戶＋品項＋生效日＋單價」長表；以出貨日當天有效單價估算槽車金額；正規表示式解析人工登打的訂單文字（kg、塊、磅、支、桶、L…）。
- **自動同步**：偵測價格表、日報表、Google 試算表訂單本子變動後自動匯入，交易式整批寫入避免資料庫鎖定。
- **部署**：Docker Compose 於 Synology NAS，搭配 ngrok 固定網址接收 LINE Webhook，開機自動啟動、異常自動重啟。

## 架構

| 層級 | 技術 | 檔案 |
|---|---|---|
| 介面 | LINE Messaging API、FastAPI | `line_bot.py` |
| AI | Gemini 2.5 Flash（function calling） | `agent_gemini.py` |
| 工具 | MCP server（Python） | `mcp_server.py` |
| 資料 | SQLite | `database/`（不上傳） |
| 同步 | openpyxl、Google Sheets API | `sync_prices.py`、`sync_tanker.py`、`sync_orders.py`、`order_parser.py` |
| 部署 | Docker Compose | `Dockerfile`、`docker-compose.yml` |

## 快速開始

```bash
pip install -r requirements.txt
cp .env.example .env          # 填入 GEMINI_API_KEY 等設定
python create_samples.py      # 產生範例銷售資料（虛構客戶）
python sync_excel.py
python agent_gemini.py        # 在終端機對話測試
```

價格表、槽車日報表與訂單本子的格式與 NAS 部署步驟見 [LINE機器人設定.md](LINE機器人設定.md)。

## 安全

- `.env`、`secrets/`（Google 服務帳戶金鑰）、資料庫與所有 Excel 資料夾都在 `.gitignore` 中。
- Google 服務帳戶只授予試算表與雲端硬碟中繼資料的唯讀權限。
- LINE Bot 驗證簽章，且只回應白名單中的使用者。

## AI 知識庫

文件問答的個人版知識庫在 [knowledge_base/](knowledge_base/README.md)，與查價助手各自獨立執行。
