FROM python:3.12-slim

WORKDIR /app

# 安装 OpenCV 与中文 PDF 导出所需基础系统库与开源中文字体
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && ([ \"$AUTO_SEED_DEMO\" = \"true\" ] && python scripts/seed.py || true) && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
