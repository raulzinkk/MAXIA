FROM python:3.12-slim-bookworm
ENV TZ=America/Sao_Paulo DATA_DIR=/data PYTHONUNBUFFERED=1 PORT=7860 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && playwright install --with-deps chromium && chmod -R a+rX /ms-playwright
COPY . .
RUN mkdir -p /data && chmod 777 /data && useradd -m -u 1000 max
USER 1000
CMD ["sh","-c","uvicorn servidor:app --host 0.0.0.0 --port ${PORT}"]
