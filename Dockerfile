# Antares 6962 Member Dashboard - attendance MVP
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DB_PATH=/data/attendance.db \
    PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as non-root; SQLite DB lives on a volume so data survives rebuilds.
RUN useradd --create-home --uid 1000 app && mkdir -p /data && chown app:app /data
USER app
VOLUME ["/data"]

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ['PORT'])" || exit 1

# --preload runs DB setup once in the master before workers fork.
CMD ["sh", "-c", "exec gunicorn --preload -w 2 -b 0.0.0.0:${PORT} app:app"]
