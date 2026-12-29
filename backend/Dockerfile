FROM python:3.12-slim

WORKDIR /app

# 安装 OpenCV 与中文 PDF 导出所需基础系统库与开源中文字体
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock

# 创建非 root 运行用户，降低容器逃逸与提权风险
RUN groupadd --system --gid 10001 appgroup \
    && useradd --system --uid 10001 --gid appgroup --home /app --shell /usr/sbin/nologin appuser

COPY --chown=appuser:appgroup . .
RUN mkdir -p /app/data /app/storage /tmp/prom_multiproc && chown -R appuser:appgroup /app /tmp/prom_multiproc

ENV LOCAL_STORAGE_DIR=/app/storage
ENV PROMETHEUS_MULTIPROC_DIR=/tmp/prom_multiproc

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)" || exit 1

# 数据库迁移已拆离至独立一次性容器/任务（python scripts/migrate.py），彻底消除多副本并发迁移竞态
CMD ["sh", "-c", "rm -rf /tmp/prom_multiproc/* && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${UVICORN_WORKERS:-2} --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}\""]
