# AI 知識庫（個人版，可銜接公司版）

登入網站後，可以上傳文件、用中文提問，答案附上文件名稱與頁碼。資料存在你自己的電腦。

**這個 repo 是公開的。** 文件、資料庫和金鑰都在 `data/` 與 `.env`，已設定不會上傳，請勿移到其他資料夾。
核准前不要放公司文件、客戶資料、價格或合約。

## 在 Windows 啟動

1. 安裝 [Python](https://www.python.org/downloads/) 3.11 以上。
2. 雙擊 `start.bat`。第一次會安裝套件，並請你建立管理員帳號。
3. 瀏覽器會開啟 <http://localhost:8100>。先上傳 `samples/` 的兩份虛構文件試試。

Mac／Linux：`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m kb start`

## 三種回答方式

| 方式 | 設定 | 資料去向 |
|---|---|---|
| 只搜尋 | 不用設定 | 不離開電腦，直接列出原文 |
| 雲端 AI | `.env` 填 `GEMINI_API_KEY` | 問題與找到的段落送到 Google |
| 本地 AI | `.env` 填 `LOCAL_LLM_URL`、`LOCAL_LLM_MODEL`（例如 Ollama） | 只在本機或內網 |

改完 `.env` 要重新啟動。Gemini 免費方案的內容會被 Google 用於改進產品，不想被使用就改用付費方案或本地 AI。

雲端 AI 只查「一般」而且已勾選「可上雲」的文件。機密文件無法勾選，連資料庫都會拒絕。

## 答案如何把關

- 沒有附上有效出處的 AI 回答不會顯示，只列出原文。
- 答案中的數字若不在引用的段落裡，會提醒你核對。
- 找不到資料時回答「資料中找不到答案」。
- 這些檢查不能保證答案正確，重要操作請點開原文確認。

## 銜接公司版

主管核准、程式碼歸屬談定之後：

1. 在公司 NAS 用 `docker-compose.yml` 部署一套**全新、空的**知識庫，`.env` 設 `KB_EDITION=company`。
2. 用 `python -m kb add-user`、`grant` 建立同事帳號與各庫權限。
3. 要帶過去的公開手冊，用 `export` 匯出、`import` 匯入。只帶指定的知識庫，不帶帳號、查詢紀錄和其他庫。
4. 「可上雲」會全部重設，由公司負責人重新核准。
5. 工作站到位後，填 `LOCAL_LLM_URL` 就能接本地模型，不必改程式。

| 個人版已具備 | 對應公司版的要求 |
|---|---|
| 登入、分庫權限、查詢紀錄 | 所有入口共用同一個後端 |
| 先依權限篩選，再交給模型 | 不越權 |
| 客戶編號、設備編號、類型、日期、機密等級 | 文件標註規則 |
| `evaluate` 標準問答 | 50 題、答對率 80% 的過關測試 |

## 常用指令

```bash
python -m kb add-user 小明                       # 新增帳號（加 --admin 為管理員）
python -m kb grant 小明 設備手冊                 # 開放一個知識庫（加 --edit 可上傳）
python -m kb add-library 新知識庫
python -m kb set-password 小明
python -m kb export 設備手冊 manuals.kbpack.zip
python -m kb import manuals.kbpack.zip --user admin
python -m kb evaluate eval_questions.sample.csv --user admin --engine cloud
```

Windows 請把 `python` 換成 `.venv\Scripts\python.exe`。備份時先關閉程式，再複製整個 `data/` 資料夾。

## 目前的限制

- 掃描的 PDF 要先做 OCR。
- 使用關鍵字搜尋，沒有語意搜尋。用 AI 回答時會先補上同義詞與中英文術語；「只搜尋」則要用文件裡的字詞。
- 不處理價格與銷量，那部分維持用 SQLite 查詢。
- `data/` 沒有加密，請開啟電腦的磁碟加密（例如 BitLocker）。

測試：`pip install -r requirements-dev.txt && python -m pytest`
