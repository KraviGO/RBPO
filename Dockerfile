FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRANSCRIBO_STORAGE=/var/lib/transcribai

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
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
# Package installation is only needed during the build.
RUN python -m pip install --no-cache-dir --upgrade 'pip==26.3.1' \
    && python -m pip install --no-cache-dir '.[payment]' \
    && python -m pip check \
    && python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.12/ensurepip/_bundled

COPY alembic.ini ./
COPY migrations/ migrations/

USER transcribai
EXPOSE 8000

HEALTHCHECK --interval=5s --timeout=5s --start-period=10s --retries=6 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=3).close()"]

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
