#!/usr/bin/env bash
# ============================================================
# deploy_host.sh — one-shot deploy for any Linux host / VPS / panel
#
# Usage (as root):
#   bash deploy_host.sh
#
# Optional env overrides:
#   REPO_URL=https://github.com/Batman2650/jesus-bot.git
#   APP_DIR=/opt/jesus-self
#   BRANCH=main
#   ROLE=all          (all | manage | selfonly)
#   METHOD=docker     (docker | python | auto)
# ============================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/jesus-self}"
REPO_URL="${REPO_URL:-https://github.com/Batman2650/jesus-bot.git}"
BRANCH="${BRANCH:-main}"
ROLE="${ROLE:-all}"
METHOD="${METHOD:-auto}"

export DEBIAN_FRONTEND=noninteractive

log() { echo -e "\033[1;36m[DEPLOY]\033[0m $*"; }
die() { echo -e "\033[1;31m[ERROR]\033[0m $*" >&2; exit 1; }

# ---------- 1) base packages ----------
if command -v apt-get >/dev/null 2>&1; then
  log "Installing base packages (git, curl, ca-certificates)..."
  apt-get update -y
  apt-get install -y --no-install-recommends git curl ca-certificates
elif command -v apk >/dev/null 2>&1; then
  log "Installing base packages (apk)..."
  apk add --no-cache git curl ca-certificates bash
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y git curl ca-certificates
fi

# ---------- 2) code ----------
if [ ! -d "$APP_DIR/.git" ]; then
  log "Cloning $REPO_URL into $APP_DIR ..."
  mkdir -p "$APP_DIR"
  git clone -b "$BRANCH" "$REPO_URL" "$APP_DIR"
else
  log "Updating existing checkout in $APP_DIR ..."
  cd "$APP_DIR"
  git fetch --all --prune
  git reset --hard "origin/$BRANCH" || git pull --ff-only
fi
cd "$APP_DIR"
log "Code at commit: $(git rev-parse --short HEAD) — $(git log -1 --pretty=%s)"

# ---------- 3) secrets ----------
if [ ! -f "$APP_DIR/.env" ]; then
  log "No .env found — creating one from .env.example."
  cp .env.example .env
  echo ""
  echo ">>> IMPORTANT: edit $APP_DIR/.env and fill in:"
  echo "    API_ID, API_HASH, DATABASE_URL, ENCRYPTION_KEY, BOT_TOKEN, ADMIN_ID, SESSION_STRING"
  echo "    Keep ENCRYPTION_KEY IDENTICAL to the old host, or all saved sessions break."
  echo ""
  if [ "${AUTO_CONTINUE:-0}" != "1" ]; then
    die "Fill $APP_DIR/.env then re-run: bash $APP_DIR/deploy_host.sh"
  fi
fi
# never let secrets leak into git
if [ -d .git ] && git ls-files --error-unmatch .env >/dev/null 2>&1; then
  log "WARNING: .env is tracked by git! Removing it from the index (file kept on disk)."
  git rm --cached .env >/dev/null 2>&1 || true
fi

# ---------- 4) pick a runtime ----------
if [ "$METHOD" = "auto" ]; then
  if command -v docker >/dev/null 2>&1; then METHOD="docker"; else METHOD="python"; fi
fi

case "$METHOD" in
docker)
  if ! command -v docker >/dev/null 2>&1; then
    log "Installing Docker..."
    curl -fsSL https://get.docker.com | sh
    systemctl enable --now docker 2>/dev/null || true
  fi
  log "Building image..."
  docker rm -f jesus-self >/dev/null 2>&1 || true
  docker build -t jesus-self:latest .
  log "Starting container (ROLE=$ROLE, port 8080)..."
  docker run -d \
    --name jesus-self \
    --restart unless-stopped \
    --env-file "$APP_DIR/.env" \
    -e "ROLE=$ROLE" \
    -e "PORT=8080" \
    -e "PYTHONUNBUFFERED=1" \
    -p 8080:8080 \
    jesus-self:latest
  ;;
python)
  log "Installing Python dependencies (this takes a few minutes)..."
  command -v python3 >/dev/null 2>&1 || die "python3 not found. Install Python 3.10+ first."
  python3 -m pip install --upgrade pip
  python3 -m pip install --no-cache-dir -r requirements.txt
  log "Starting with ROLE=$ROLE ..."
  set -a; . "$APP_DIR/.env"; set +a
  export ROLE PORT="${PORT:-8080}" PYTHONUNBUFFERED=1
  nohup python3 -u start_all.py > bot_out.log 2>&1 &
  echo $! > /tmp/jesus-self.pid
  ;;
*) die "Unknown METHOD=$METHOD (use docker or python)" ;;
esac

# ---------- 5) health ----------
log "Waiting for the app to come up..."
sleep 6
if curl -fsS "http://127.0.0.1:8080/" >/dev/null 2>&1; then
  log "Health OK → $(curl -fsS http://127.0.0.1:8080/)"
else
  log "Health check failed. Recent logs:"
  if [ "$METHOD" = "docker" ]; then docker logs --tail 60 jesus-self || true
  else tail -n 60 bot_out.log || true; fi
fi

echo ""
echo "================ NEXT ================"
if [ "$METHOD" = "docker" ]; then
  echo " Logs : docker logs -f jesus-self"
  echo " Stop : docker rm -f jesus-self"
else
  echo " Logs : tail -f $APP_DIR/bot_out.log"
  echo " Stop : kill \$(cat /tmp/jesus-self.pid)"
fi
echo " URL  : http://<server-ip>:8080/   (point UptimeRobot here every 5 min)"
echo "======================================"
