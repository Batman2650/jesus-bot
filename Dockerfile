FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 \
    PIP_NO_CACHE_DIR=1

# yt-dlp needs ffmpeg, gTTS needs nothing but curl is handy for health checks
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

# Render/SnapDeploy/Railway inject PORT; default 8080 keeps local docker-compose simple
ENV PORT=8080
EXPOSE 8080

# start_all.py already binds a tiny aiohttp health server on $PORT
CMD ["python", "-u", "start_all.py"]
