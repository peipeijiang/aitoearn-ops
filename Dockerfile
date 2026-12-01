FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright

WORKDIR /app
COPY requirements.txt .
ARG PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
RUN pip install --no-cache-dir --timeout 120 --retries 5 \
    --index-url "$PIP_INDEX_URL" -r requirements.txt \
    && playwright install --with-deps chromium
COPY app ./app

RUN useradd --create-home --uid 10001 ops \
    && mkdir -p /data/media /data/thumbnails /run/aitoearn \
    && chown -R ops:ops /app /data /run/aitoearn

USER ops
EXPOSE 8090
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090", "--proxy-headers", "--forwarded-allow-ips", "*"]

