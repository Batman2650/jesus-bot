# py-tgcalls 1.2.x depends on the `tgcalls` C++ extension which has NO
# cp311 wheels on PyPI (only cp36..cp310). Python 3.11 → import fails
# silently at runtime → voice playback never works. Stay on 3.10.
FROM python:3.10-slim

ENV PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 \
    PIP_NO_CACHE_DIR=1

# yt-dlp needs ffmpeg, gTTS needs nothing but curl is handy for health checks
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install --no-cache-dir --force-reinstall -r requirements.txt

# Fail the build (not at runtime) if py-tgcalls cannot be imported.
RUN python -c "import pytgcalls, ntgcalls; print('py-tgcalls OK:', pytgcalls.__file__); print('ntgcalls OK:', ntgcalls.__file__)" \
    || (echo 'ERROR: py-tgcalls/ntgcalls import failed. Voice playback would silently do nothing.' >&2 && exit 1)

COPY . .

# Render/SnapDeploy/Railway inject PORT; default 8080 keeps local docker-compose simple
ENV PORT=8080
EXPOSE 8080

# start_all.py already binds a tiny aiohttp health server on $PORT
CMD ["python", "-u", "start_all.py"]
