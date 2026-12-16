#!/usr/bin/env bash
# One-shot deploy helper for RAW (rawhq.io) Linux servers.
# Usage on the server (as root):
#   bash deploy_raw.sh <git-repo-url>
# Requires: /opt/jesus-self/.env to already exist with your secrets.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/jesus-self}"
REPO_URL="${1:-}"

if [ -z "$REPO_URL" ]; then
  echo "Usage: bash deploy_raw.sh <git-repo-url>"
  exit 1
fi

# 1) Docker
export DEBIAN_FRONTEND=noninteractive
if ! command -v docker >/dev/null 2>&1; then
  echo "[1/4] Installing Docker..."
  apt-get update -y
  apt-get install -y ca-certificates curl git
  curl -fsSL https://get.docker.com | sh
  systemctl enable --now docker
else
  echo "[1/4] Docker already installed."
fi

if ! command -v git >/dev/null 2>&1; then
  apt-get update -y && apt-get install -y git
fi

# 2) Code
if [ ! -d "$APP_DIR/.git" ]; then
  echo "[2/4] Cloning repo into $APP_DIR..."
  mkdir -p "$APP_DIR"
  git clone "$REPO_URL" "$APP_DIR"
else
  echo "[2/4] Repo exists, pulling latest..."
  cd "$APP_DIR" && git pull --ff-only || true
fi
cd "$APP_DIR"

# 3) Secrets check
if [ ! -f "$APP_DIR/.env" ]; then
  echo "[3/4] ERROR: $APP_DIR/.env not found."
  echo "Create it first:  cp .env.example .env && nano .env"
  echo "Paste the SAME values you had in Render (especially ENCRYPTION_KEY)."
  exit 1
fi
echo "[3/4] .env found."

# 4) Build & run
echo "[4/4] Building image..."
docker rm -f jesus-self >/dev/null 2>&1 || true
docker build -t jesus-self:latest .
docker run -d \
  --name jesus-self \
  --restart unless-stopped \
  --env-file "$APP_DIR/.env" \
  -p 8080:8080 \
  jesus-self:latest

echo ""
echo "Done. Checking health..."
sleep 5
curl -fsS http://127.0.0.1:8080/ || true
echo ""
echo "Logs: docker logs -f jesus-self"
