#!/usr/bin/env bash
# ============================================================
# setup_vps.sh — Generic one-shot setup for Jesus Self on any
# Debian/Ubuntu VPS (Devsky, RAW, Oracle, etc.)
#
# Usage:  sudo bash setup_vps.sh
# ============================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/jesus-self}"
APP_USER="${APP_USER:-jesus}"
REPO_URL="${REPO_URL:-https://github.com/Batman2650/jesus-bot.git}"
SERVICE_NAME="${SERVICE_NAME:-jesus.service}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run as root: sudo bash $0"
  exit 1
fi

echo "[1/7] Installing OS packages..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  python3 python3-venv python3-pip \
  ffmpeg ca-certificates curl git build-essential \
  libpq-dev logrotate

if ! id -u "$APP_USER" >/dev/null 2>&1; then
  echo "[2/7] Creating system user '$APP_USER'..."
  useradd -m -s /bin/bash "$APP_USER"
fi

echo "[3/7] Preparing app directory $APP_DIR ..."
mkdir -p "$APP_DIR"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

if [ ! -f "$APP_DIR/start_all.py" ]; then
  echo "Cloning $REPO_URL ..."
  sudo -u "$APP_USER" git clone "$REPO_URL" "$APP_DIR"
else
  echo "Updating existing checkout ..."
  sudo -u "$APP_USER" git -C "$APP_DIR" pull --ff-only origin main || true
fi

echo "[4/7] Checking .env ..."
if [ ! -f "$APP_DIR/.env" ]; then
  echo "WARNING: $APP_DIR/.env not found. Create it with:"
  echo "  API_ID, API_HASH, SESSION_NAME, DATABASE_URL, ENCRYPTION_KEY,"
  echo "  BOT_TOKEN, ADMIN_ID, SESSION_STRING, ROLE=all, PORT=8080"
fi

echo "[5/7] Creating virtualenv and installing requirements ..."
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
fi
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

echo "[6/7] Writing systemd unit ..."
cat >"/etc/systemd/system/$SERVICE_NAME" <<UNIT
[Unit]
Description=Jesus Self bot (mgmt + selfbots)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=-$APP_DIR/.env
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONPATH=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python -u $APP_DIR/start_all.py
Restart=always
RestartSec=5
StandardOutput=append:$APP_DIR/bot_out.log
StandardError=append:$APP_DIR/bot_err.log

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable "$SERVICE_NAME"

echo "[7/7] Starting service ..."
if [ -f "$APP_DIR/.env" ]; then
  systemctl restart "$SERVICE_NAME"
  sleep 3
  systemctl status "$SERVICE_NAME" --no-pager || true
else
  echo "Skipping start (no .env). Add .env then: systemctl start $SERVICE_NAME"
fi

cat >/etc/logrotate.d/jesus-self <<LR
$APP_DIR/bot_out.log $APP_DIR/bot_err.log {
    weekly
    rotate 4
    compress
    missingok
    notifempty
    copytruncate
}
LR

echo ""
echo "========================================================"
echo " DONE."
echo "  Logs:   tail -f $APP_DIR/bot_out.log $APP_DIR/bot_err.log"
echo "  Health: curl http://127.0.0.1:\${PORT:-8080}/healthz"
echo "  Status: systemctl status $SERVICE_NAME"
echo "========================================================"
