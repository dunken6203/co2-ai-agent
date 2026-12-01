FROM python:3.12-slim

# 時區設成台灣，AI 才會用正確的「今天」換算日期
ENV TZ=Asia/Taipei PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 程式碼放進映像檔；database 與 price_excel 由 docker-compose 掛載 NAS 資料夾
COPY *.py ./

CMD ["python", "line_bot.py"]
