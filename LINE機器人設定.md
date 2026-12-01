# LINE 查價機器人設定步驟（NAS + Docker）

架構：LINE → ngrok 固定網址 → NAS 上的 Docker（line_bot.py + AI 助理）→ co2.db
NAS 開機會自動啟動；程式當掉會自動重開；價格 Excel 存檔後約 1 分鐘內自動同步。

## 一、確認 NAS 支援 Docker

- 群暉 Synology：套件中心能安裝「Container Manager」
- 威聯通 QNAP：App Center 能安裝「Container Station」
- 找不到這個套件，代表該型號不支援 Docker，請告訴我型號再改用其他方式。

## 二、LINE Developers 設定（沿用美股簡報的帳號）

1. https://developers.line.biz/console/ → 選美股簡報機器人的 Channel。
2. Basic settings → 複製 `Channel secret`。
3. Messaging API → 複製 `Channel access token`（美股簡報那組可沿用）。
4. LINE Official Account Manager → 回應設定：「Webhook」開啟、「自動回應訊息」關閉。
   （美股簡報用 push 推播，不受影響；群組訊息機器人一律不回應。）

## 三、ngrok 帳號

1. 到 https://ngrok.com 註冊免費帳號。
2. 後台 Your Authtoken → 複製 authtoken。
3. 後台 Domains → 記下系統配給的固定網址（例如 abc-123.ngrok-free.app）。

## 四、把專案放到 NAS（群暉）

1. 安裝 Container Manager 後，DSM 會自動建立一個叫 `docker` 的共用資料夾。
2. 在辦公室電腦用檔案總管連到 NAS：網址列輸入 `\\NAS的IP\docker`（例如 `\\192.168.1.20\docker`），登入 NAS 帳號。
   建議右鍵「連線網路磁碟機」，之後改 Excel 比較方便。
3. 在 `docker` 裡新增資料夾 `co2-ai-agent`。
4. 從 `C:\AI-Projects\co2-ai-agent` 複製以下到 NAS 的 `docker\co2-ai-agent`：
   - 所有 `.py` 檔
   - `requirements.txt`、`Dockerfile`、`docker-compose.yml`、`.dockerignore`
   - `database` 資料夾、`price_excel` 資料夾
   - `.env`（直接複製你電腦上那份，再補填下面幾項）
5. 用記事本打開 NAS 上的 `.env`，補上（格式參考 `.env.example`）：
   ```
   LINE_CHANNEL_SECRET=（LINE Basic settings 的 Channel secret）
   LINE_CHANNEL_ACCESS_TOKEN=（LINE Messaging API 的 Channel access token）
   LINE_ALLOWED_USER_IDS=
   LINE_ADMIN_USER_ID=
   NGROK_AUTHTOKEN=（ngrok 後台 Your Authtoken）
   NGROK_DOMAIN=（ngrok 後台 Domains 的網址，不含 https://）
   ```
   完成後資料夾應該長這樣：
   ```
   docker/co2-ai-agent/
   ├─ .env
   ├─ .dockerignore
   ├─ Dockerfile
   ├─ docker-compose.yml
   ├─ requirements.txt
   ├─ agent_gemini.py  line_bot.py  mcp_server.py  sync_prices.py …
   ├─ database/co2.db
   └─ price_excel/乾冰CO2單價.xlsx
   ```

## 五、在 Container Manager 建立並啟動（群暉）

1. DSM 主選單 → 開啟 **Container Manager**。
2. 左側點 **專案（Project）** → 右上 **新增（Create）**。
3. 一般設定：
   - **專案名稱**：`co2-line-bot`（只能用小寫英文、數字、- 或 _）
   - **路徑**：按「設定路徑」，選 `docker` → `co2-ai-agent`
   - **來源**：因為資料夾裡已經有 `docker-compose.yml`，會跳出詢問是否使用現有的檔案，選 **是／使用現有的 docker-compose.yml**。
     下方會顯示檔案內容，不用修改。
   - 按 **下一步**。
4. **網頁入口設定（Web Station）**：不要勾選，直接 **下一步**。
5. **摘要**：勾選「**建立完成後啟動專案**」→ **完成**。
6. 會跳出建置視窗，第一次要下載 Python 並安裝套件，約 3～10 分鐘，看到「Exit Code: 0」就成功了，按 **關閉**。
7. 確認執行狀態：
   - 專案列表中 `co2-line-bot` 顯示綠色「執行中」。
   - 左側 **容器（Container）** 應有 `co2-line-bot` 和 `co2-line-ngrok` 兩個，都是執行中。
8. 看執行紀錄：**容器** → 點 `co2-line-bot` → **詳細資料** → **日誌（Log）** 分頁，應看到：
   ```
   MCP 連線成功，8 個工具；授權使用者 0 位
   已啟用價格表自動同步
   價格同步完成： 價格同步完成！
   ```
   `co2-line-ngrok` 的日誌應看到 `started tunnel` 和你的網址。

> 介面文字依 DSM 版本可能略有不同，對應的英文名稱寫在括號中。

### 什麼時候要「建置」？

- 改了 `.env`（例如新增授權的人）或覆蓋了 `.py` 檔：專案 → 選 `co2-line-bot` → **動作** → **建置（Build）**，完成後會自動重新啟動。
- 只改價格 Excel：**什麼都不用做**，會自動同步。

### 常見問題

| 狀況 | 原因與處理 |
|---|---|
| 建置時出現 `.env not found` | `.env` 沒複製到 NAS，或檔名被存成 `.env.txt` |
| bot 日誌出現 `請在 .env 設定 LINE_CHANNEL_SECRET` | `.env` 少填 LINE 的兩個值 |
| ngrok 日誌出現 `authentication failed` | `NGROK_AUTHTOKEN` 填錯 |
| ngrok 日誌出現 domain 相關錯誤 | `NGROK_DOMAIN` 要和 ngrok 後台完全一樣，且不含 https:// |
| 容器一直重新啟動 | 看 bot 日誌最後幾行，截圖給我 |

### 沒有 Container Manager（DSM 7.2 以前，只有「Docker」套件）：用 SSH

1. 控制台 → **終端機和 SNMP** → 勾選「**啟動 SSH 功能**」（連接埠 22）→ 套用。
2. 在辦公室電腦開 PowerShell，連進 NAS（帳號要是管理員）：
   ```
   ssh 你的NAS帳號@NAS的IP
   ```
   第一次會問 `Are you sure you want to continue connecting`，輸入 `yes`；再輸入 NAS 密碼（打字時畫面不會顯示）。
3. 切換成管理員權限（會再問一次密碼）：
   ```
   sudo -i
   ```
4. 進入專案資料夾並啟動（第一次約 3～10 分鐘）：
   ```
   cd /volume1/docker/co2-ai-agent
   docker-compose up -d --build
   ```
   最後出現 `Creating co2-line-bot ... done` 和 `Creating co2-line-ngrok ... done` 就成功了。
5. 看執行紀錄（Ctrl+C 離開，不會停止程式）：
   ```
   docker-compose logs -f bot
   docker-compose logs ngrok
   ```
   也可以在 DSM 的 **Docker** 套件 → **容器** → 點 `co2-line-bot` → **詳細資料** → **日誌** 查看。
6. 輸入 `exit` 兩次離開 SSH。之後 NAS 開機會自動啟動，不用再登入。

**改了 `.env` 或 `.py` 檔之後**：照第 2～3 步連進去，執行
```
cd /volume1/docker/co2-ai-agent
docker-compose up -d --build
```

> 如果 `docker` 共用資料夾不在 `/volume1`，可用 `ls /volume*/docker` 找到實際位置。
> 若出現 `docker-compose: command not found`，改用 `docker compose up -d --build`（中間是空格）。

## 六、接上 LINE 並授權

1. LINE Developers → Messaging API → Webhook URL 填 `https://你的固定網址/callback` → Verify 顯示 Success → 開啟 Use webhook。
2. 手機加機器人好友，一對一傳「我的ID」。
3. 把 `U` 開頭的 ID 填進 `.env` 的 `LINE_ALLOWED_USER_IDS`（多人用逗號分隔）和 `LINE_ADMIN_USER_ID`（同步失敗時通知你）。
4. 重新啟動：Container Manager → 專案 → `co2-line-bot` → 動作 → **建置**；沒有 Container Manager 的用 SSH 執行 `docker-compose up -d --build`。
5. 傳「說明」，再試問「某客戶 45KG 多少？」（換成實際客戶名稱）。

## 槽車出貨量（日報表）與拉料（進貨）

| 資料 | NAS 資料夾 | 讀取內容 |
|---|---|---|
| 出貨 | `/volume1/<共用資料夾>/槽車日報表` | 每月「xxx xx月槽車日報表」各客戶每天出貨 kg（不讀下半部進貨、代運、代送區） |
| 拉料 | `/volume1/<共用資料夾>/每月拉料總噸數` | 114 年以後格式「1月」「2月」…各供應商每天拉料 kg（110～113 年舊格式不讀） |

- 年月判斷：日報表以表內 D1（114年07月）為準；拉料以檔名（-115）和工作表名稱（6月）為準。表上寫錯時會在日誌提醒。
- 拉料食品區與工業區同一天、同供應商、同量的車只算一次。
- 拉料表的「總噸數」列是訂單結算數，和每天實際加總不同時只提醒，不影響資料。

### 設定（NAS）

1. `.env` 要有這兩行（已幫你填好）：
   ```
   TANKER_HOST_DIR=/volume1/<共用資料夾>/槽車日報表
   PICKUP_HOST_DIR=/volume1/<共用資料夾>/每月拉料總噸數
   ```
2. SSH 進去執行 `docker-compose up -d --build`。
3. `docker-compose logs bot` 會列出每個檔案匯入了哪些月份。之後這兩個資料夾的檔案存檔，約 1 分鐘內自動更新。

### 在自己電腦手動匯入

- 把日報表、拉料檔放進 `tanker_excel` 資料夾（可分子資料夾）→ `python sync_tanker.py`

### 客戶對照表（price_excel\槽車客戶對照.xlsx）

日報表和單價表的客戶名稱寫法不同（例如「甲公司<二廠>」↔「二廠(甲公司）」），靠這張表對應。

| 欄位 | 用途 |
|---|---|
| 日報表名稱 | 日報表上的寫法，同一客戶不同月份的寫法各一列 |
| 價格表客戶 | 單價表「客戶」欄的名稱，用來查當天單價；也是統計時合併的名稱 |
| 類別 | 工業／食品 |
| 計入銷量 | 否＝不算進銷量（例如只是標記） |
| 確認 | 「是」才會計算金額；「待確認」只算 kg |

- 日報表出現新客戶名稱時，執行 `python sync_tanker.py --suggest`，會自動把新名稱加到對照表最下面並附建議（黃底＝待確認）。
- 估計金額＝出貨當天有效的牌價 × kg，未含稅、運費、折讓。

## 訂單本子（Google 試算表）

每月一份「115年11月本子」，每天一張「11/10」。程式讀「品項、客戶名稱、品名、備註、key單」欄，把品名拆成數量：

| 品名寫法 | 讀成 |
|---|---|
| `3mm*200kg`、`16mm* 250 kg`、`粉筆*43KG` | 乾冰 kg |
| `5kg塊* 4 塊` | 乾冰 20 kg（塊重 × 塊數） |
| `塊*1100磅` | 乾冰約 499 kg（磅換算） |
| `12kg*22` | 乾冰 264 kg（直接相乘） |
| `CO2 30KG* 4支`、`CO2*2吊`、`30kg*8支` | CO2 鋼瓶（沒寫氣體推定為 CO2） |
| `20支`（沒寫氣體與容量） | 可樂瓶 |
| `LN2*3桶`、`LN2*20L`、`LO*1桶` | 液態氮／液態氧 |
| `AR*5支`、`N2*1支`、`混合氣*1支` | 氬氣、氮氣、混合氣 |

- 沒填數量（`16mm*  kg`）或寫「待確認」的不計入數量，查詢時會列出。
- 廠內（.env 的 ORDER_INTERNAL_PREFIXES 與備料）、借料、取消、不計價預設不計入。
- .env 的 ORDER_SKIP_SHEETS 列出的工作表不讀。
- 估計金額＝訂單日有效牌價 × 數量；客戶名稱和單價表對不上的（例如「中-」「嘉-」個人客戶）不估金額。

### 第一次設定：Google 服務帳戶（約 15 分鐘）

1. 到 https://console.cloud.google.com/ ，用管理這些本子的 Google 帳號登入，上方選一個專案（可用 Gemini API 金鑰那個專案，或建立新專案）。
2. 左上選單 →「API 和服務」→「程式庫」，搜尋並**啟用** `Google Sheets API`、`Google Drive API`。
3. 左上選單 →「IAM 與管理」→「服務帳戶」→「建立服務帳戶」，名稱填 `co2-order-reader`，角色不用選，按「完成」。
4. 點剛建好的服務帳戶 →「金鑰」分頁 →「新增金鑰」→「建立新的金鑰」→ 選 **JSON** → 會下載一個 .json 檔。
   （公司 Google Workspace 若禁止建立金鑰，需請管理員開放。）
5. 把 .json 檔改名為 `google_sa.json`，放到 NAS 的 `docker\co2-ai-agent\secrets\`（新建 secrets 資料夾）。這是金鑰，不要放到其他地方或傳給別人。
6. 複製服務帳戶的 email（`co2-order-reader@專案名稱.iam.gserviceaccount.com`）。
7. 到 Google 雲端硬碟，對**放每月本子的資料夾**按右鍵 →「共用」→ 貼上 email → 權限選「**檢視者**」→ 取消「通知使用者」→ 傳送。
   （本子不在同一個資料夾的話，就對每份試算表各共用一次。）
8. NAS 上的 `.env` 加上：
   ```
   ORDER_DRIVE_FOLDER_ID=資料夾網址 folders/ 後面那串
   ```
   或只指定試算表：
   ```
   ORDER_SHEET_IDS=<試算表ID>
   ```
9. SSH 執行 `docker-compose up -d --build`（這次要重新安裝套件，會比較久）。
10. `docker-compose exec bot python sync_orders.py` 應顯示「115年11月本子：xxx 筆（Google）」。之後每 10 分鐘自動檢查，有變動的月份才重讀。

### 不用服務帳戶：手動下載

試算表「檔案 → 下載 → Microsoft Excel」，檔名保留「115年11月本子」，放進 `order_excel` 資料夾（NAS 要另外掛載）即可。

## 日常使用

- **改日報表或客戶對照表**：存檔即可，約 1 分鐘內自動同步。
- **改價格**：在辦公室電腦打開 NAS 上的 `price_excel\乾冰CO2單價.xlsx` → 修改 → 存檔。約 1 分鐘內自動同步，不用做其他事。
  同步失敗（例如單價打成文字）會 LINE 通知管理員，資料庫保留上一版價格。
- **加人**：ID 加進 `.env` → 專案「建置」。
- **改程式**（例如我幫你更新 .py）：覆蓋 NAS 上的檔案 → 重新建置（Container Manager 專案「建置」，或 `docker compose up -d --build`）。
- LINE 裡輸入「新話題」可清除對話記憶。

## 注意

- 回覆優先用 reply（免費）；AI 太慢時改用 push，push 會計入官方帳號每月免費訊息則數。
- ngrok 免費方案有每月流量與請求數上限，文字查價用量很小；以 ngrok 官網目前方案為準。
- `.env` 內有金鑰，NAS 共用資料夾權限請只開給需要的人。
