FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 KB_DATA_DIR=/data KB_HOST=0.0.0.0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY kb ./kb
CMD ["python", "-m", "kb", "start", "--no-browser"]
