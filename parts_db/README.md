# 零件與設備查詢

把 BOM Excel 匯入 SQLite，查「這個零件用在哪些設備」，也能列出一台設備的所有零件。全程在本機執行，不連網，也不經過 AI。

> **BOM 含進貨單價和廠商名稱，屬公司機密。** 主管核准前只用虛構範例試用，不要匯入真檔。
> 這個 repo 是公開的：Excel 和 `data/` 已設定不會上傳，也不要把真實品號、單價或廠商寫進程式和測試。

## 在 Windows 使用

1. 安裝 [Python](https://www.python.org/downloads/) 3.11 以上。
2. 雙擊 `start.bat`。第一次會安裝套件，並匯入虛構範例。
3. 輸入 `DEMO-001` 查零件，或輸入 `T1` 列出設備的零件。

核准後，把 BOM Excel 拖到 `start.bat` 上就會匯入，並取代原有資料。

## 指令

```bash
pip install -r requirements.txt
python sample.py                          # 產生虛構範例
python parts.py import BOM.xlsx           # 匯入（--skip 分頁名 可略過分頁）
python parts.py                           # 進入查詢畫面
python parts.py find DEMO-001             # 查零件，可用品號、品名或規格
python parts.py machine T1                # 列出設備的零件
```

## 匯入規則

- 每個分頁是一台設備。「它類」「噴嘴」是類別，查詢時另外標示，不當成設備。
- 「總覽」不匯入，只用來比對：總覽有、分頁沒有的品號會列在報告。
- 表頭可以在前 10 列的任何一列，依欄名辨識，多出的小計欄會忽略。
- 同一品號若有不同品名，視為不同零件，分開顯示並提醒。
- 單價有就匯入，空白或 0 視為沒有。同一零件有多種單價時全部列出，附廠商和來源分頁。
- 數量照原文保存，例如「1組」。
- 分頁找不到表頭時整批不匯入，保留原有資料。
- 需要核對的項目寫在 `data/匯入報告.txt`。

## 資料表

| 資料表 | 內容 |
|---|---|
| `parts` | 零件：品號、品名 |
| `sheets` | 設備或類別 |
| `usages` | 用料：零件、設備、規格、廠商、備註、單價、數量、Excel 列號 |
| `import_info` | 來源檔名與匯入時間 |

## 目前的限制

- 沒有登入和權限，拿到資料庫檔的人就看得到單價。接上公司網站時，要由後端依權限決定誰能看單價和廠商。
- 沒有接 LINE 或 Gemini。
- 不計算成本。

測試：`pip install -r requirements-dev.txt && python -m pytest`
