FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HUB_HOST=0.0.0.0 \
    HUB_PORT=8765 \
    HUB_DB_PATH=/data/thormcp-hub.db

WORKDIR /app

RUN groupadd -g 999 -r thormcp && useradd -u 999 -r -g thormcp -d /app -s /sbin/nologin thormcp \
    && mkdir -p /data && chown 999:999 /data

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir .

USER thormcp

VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.getenv('HUB_PORT', '8765'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)"

CMD ["thormcp-hub"]
