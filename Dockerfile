FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRANSCRIBO_STORAGE=/var/lib/transcribai

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 transcribai \
    && useradd --uid 10001 --gid transcribai --no-create-home --shell /usr/sbin/nologin transcribai \
    && install -d -m 0700 -o transcribai -g transcribai \
           /var/lib/transcribai /var/lib/transcribai/incoming /var/lib/transcribai/files

WORKDIR /app

COPY pyproject.toml ./
COPY app/ app/
COPY worker/ worker/
COPY payment_stub/ payment_stub/
RUN python -m pip install --no-cache-dir '.[payment]' && python -m pip check

COPY alembic.ini ./
COPY migrations/ migrations/

USER transcribai
EXPOSE 8000

HEALTHCHECK --interval=5s --timeout=5s --start-period=10s --retries=6 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=3).close()"]

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
