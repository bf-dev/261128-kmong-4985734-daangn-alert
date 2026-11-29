FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/app/data \
    TZ=Asia/Seoul \
    MALLOC_ARENA_MAX=2

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY wsgi.py ./

RUN mkdir -p /app/data
VOLUME ["/app/data"]
EXPOSE 8080
# /livez only: a stalled poller must not make Docker restart the container (its database is
# not on a volume, so a restart loses state until safe-deploy imports it). /healthz is the
# deep check used by our own monitoring and answers 503 when the poller stalls.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/livez || exit 1

# One worker: the polling loop and the watchdog live in this process as threads.
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--timeout", "90", \
     "--bind", "0.0.0.0:8080", "--access-logfile", "-", "wsgi:app"]
