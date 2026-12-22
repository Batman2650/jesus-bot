#!/usr/bin/env bash
# ============================================================
# redeploy.sh — one-command update + restart, no root needed.
#
# Works on shared panel hosts (InstaBox / Enzonic / ...) where the
# app lives in ~/app and Docker is unavailable.
#
# Usage:
#   bash redeploy.sh                 # update code + deps + start
#   bash redeploy.sh --no-deps       # skip pip install (faster)
#   APP_DIR=/home/user/app bash redeploy.sh
# ============================================================
set -euo pipefail

# ---- locate the project ------------------------------------------------
if [ -n "${APP_DIR:-}" ] && [ -d "$APP_DIR" ]; then
  cd "$APP_DIR"
elif [ -d "$HOME/app" ] && [ -f "$HOME/app/start_all.py" ]; then
  cd "$HOME/app"
elif [ -f "./start_all.py" ]; then
  : # already in the project root
else
  echo "[ERROR] Project root not found. Run this from the repo folder or set APP_DIR=/path/to/app" >&2
  exit 1
fi

echo "[1/4] Project: $(pwd)"

# ---- update code -------------------------------------------------------
BRANCH="${BRANCH:-main}"
if [ -d .git ]; then
  echo "[2/4] Pulling origin/$BRANCH ..."
  git fetch --all --prune
  # reset --hard keeps local edits from blocking the update; .env is untracked
  git reset --hard "origin/$BRANCH"
  echo "      Now at $(git rev-parse --short HEAD) — $(git log -1 --pretty=%s)"
else
  echo "[2/4] Not a git checkout — skipping update."
fi

# ---- secrets -----------------------------------------------------------
if [ ! -f .env ]; then
  echo "[ERROR] .env missing in $(pwd). Create it first (see .env.example)." >&2
  exit 1
fi

# ---- dependencies ------------------------------------------------------
if [ "${1:-}" != "--no-deps" ]; then
  echo "[3/4] Installing dependencies ..."
  python3 -m pip install --no-cache-dir -r requirements.txt
else
  echo "[3/4] Skipping dependency install (--no-deps)."
fi

# ---- run ---------------------------------------------------------------
export PYTHONUNBUFFERED=1
export ROLE="${ROLE:-all}"
export PORT="${PORT:-8080}"

# load .env so $ROLE / $PORT inside it win
set -a
. ./.env
set +a

echo "[4/4] Starting (ROLE=${ROLE}, PORT=${PORT}) ..."
exec python3 -u start_all.py
