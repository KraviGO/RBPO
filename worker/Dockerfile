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
RUN python -m pip install --no-cache-dir '.[speech]' && python -m pip check

ARG WHISPER_MODEL=tiny
RUN HF_HUB_DISABLE_XET=1 python -c 'from faster_whisper.utils import download_model; import os; download_model(os.environ["WHISPER_MODEL"], output_dir="/opt/models/whisper")'

ENV TRANSCRIBO_WHISPER_MODEL=/opt/models/whisper \
    TRANSCRIBO_WHISPER_LOCAL_ONLY=true \
    HF_HUB_OFFLINE=1

USER transcribai

HEALTHCHECK --interval=5s --timeout=5s --start-period=10s --retries=6 \
    CMD ["python", "-m", "worker.health"]

CMD ["python", "-m", "worker.main"]
