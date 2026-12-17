# Pinned Mihomo binary for Cloud workspace proxy routes.
FROM metacubex/mihomo:v1.19.34@sha256:4c2495d705f152897a58eac410350f243835fd01ce2fe44949a571faa824d532 AS cloud-proxy

FROM python:3.12-slim

# The server has no read access to GitHub, so the image carries the commit it was
# built from; `docker inspect` answers "what is running?" without trusting a checkout.
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.revision=$GIT_SHA
LABEL org.opencontainers.image.source=https://github.com/peipeijiang/aitoearn-ops

ARG DEBIAN_MIRROR=https://mirrors.cloud.tencent.com/debian
ARG DEBIAN_SECURITY_MIRROR=https://mirrors.cloud.tencent.com/debian-security
RUN test -f /etc/apt/sources.list.d/debian.sources \
    && grep -q 'http://deb.debian.org/debian-security' /etc/apt/sources.list.d/debian.sources \
    && sed -i \
        -e "s|http://deb.debian.org/debian-security|${DEBIAN_SECURITY_MIRROR}|g" \
        -e "s|http://deb.debian.org/debian|${DEBIAN_MIRROR}|g" \
        /etc/apt/sources.list.d/debian.sources

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright

WORKDIR /app
COPY requirements.txt .
ARG PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
RUN pip install --no-cache-dir --timeout 120 --retries 5 \
    --index-url "$PIP_INDEX_URL" -r requirements.txt \
    && playwright install --with-deps chromium \
    && apt-get update \
    && apt-get install -y --no-install-recommends curl fonts-liberation \
    && curl -fsSL -o /tmp/chrome.deb \
        https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && rm /tmp/chrome.deb \
    && rm -rf /var/lib/apt/lists/*
COPY --from=cloud-proxy /mihomo /usr/local/bin/mihomo
# Desktop font stacks (Helvetica Neue / Segoe UI / system-ui) must not fall back
# to the CJK font: that changes text metrics in every rendered page.
COPY docker/fontconfig/60-aitoearn-aliases.conf /etc/fonts/conf.d/60-aitoearn-aliases.conf
COPY app ./app

RUN useradd --create-home --uid 10001 ops \
    && mkdir -p /data/media /data/thumbnails /run/aitoearn \
    && chown -R ops:ops /app /data /run/aitoearn

USER ops
EXPOSE 8090
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090", "--proxy-headers", "--forwarded-allow-ips", "*"]

