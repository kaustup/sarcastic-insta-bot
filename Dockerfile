FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    SESSION_PATH=/app/data/session.json \
    HEARTBEAT_PATH=/app/data/heartbeat

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY main.py config.py ig_handler.py ai_handler.py image_handler.py ./

RUN useradd --create-home botuser \
    && mkdir -p /app/data \
    && chown -R botuser:botuser /app
USER botuser

# session.json lives on the volume so logins survive container recreation.
VOLUME ["/app/data"]

HEALTHCHECK --interval=60s --timeout=10s --start-period=180s --retries=3 \
    CMD python -c "import os,sys,time; p=os.environ.get('HEARTBEAT_PATH',''); sys.exit(0 if p and os.path.exists(p) and time.time()-os.path.getmtime(p) < 180 else 1)"

CMD ["python", "main.py"]
