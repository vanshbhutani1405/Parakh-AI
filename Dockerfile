# Parakh AI voice agent worker, for LiveKit Cloud (`lk agent create` / `lk agent deploy`).
# Only agent/ and core/ are copied. The API, web app, tests and any .env stay out of the image.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# onnxruntime (Silero VAD, local turn model) needs the OpenMP runtime on slim images.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN adduser --disabled-password --gecos "" --uid 10001 appuser
WORKDIR /app

COPY requirements.lock ./
RUN pip install --only-binary=:all: -r requirements.lock

COPY agent ./agent
COPY core ./core
RUN chown -R appuser:appuser /app
USER appuser

# Fetch plugin model files at build time so a cold start never waits on a download.
RUN python -m livekit.agents download-files

# Secrets (DATABASE_URL, GNANI_*, ...) are supplied by the platform at run time, never baked in.
CMD ["python", "-m", "agent.worker", "start"]
