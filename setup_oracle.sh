#!/usr/bin/env bash
# ============================================================
# setup_oracle.sh — One-shot setup for Jesus Self on Oracle Cloud
# Target: Ubuntu 22.04 / 24.04 on Oracle Arm A1 (Ampere) or AMD
# Usage:  sudo bash setup_oracle.sh
# ============================================================
set -euo pipefail

APP_DIR="/opt/jesus-self"
APP_USER="jesus"
REPO_URL="${REPO_URL:-}"   # optional: git clone URL

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run as root: sudo bash $0"
  exit 1
fi

echo "[1/9] Installing OS packages..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  python3 python3-venv python3-pip \
  ffmpeg ca-certificates curl git build-essential \
  libpq-dev stress-ng ufw logrotate

# Oracle images ship iptables rules that block all ports except 22.
# UFW would conflict; use iptables directly.
echo "[2/9] Opening port 8080 (health check) in iptables..."
iptables -I INPUT 6 -m state --state NEW -p tcp --dport 8080 -j ACCEPT || true
netfilter-persistent save 2>/dev/null || true

if ! id -u "$APP_USER" >/dev/null 2>&1; then
  echo "[3/9] Creating system user '$APP_USER'..."
  useradd -m -s /bin/bash "$APP_USER"
fi

echo "[4/9] Preparing app directory $APP_DIR ..."
mkdir -p "$APP_DIR"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

if [ ! -f "$APP_DIR/start_all.py" ]; then
  if [ -z "$REPO_URL" ]; then
    echo "ERROR: $APP_DIR is empty and REPO_URL is not set."
    echo "Either:  REPO_URL=https://github.com/you/repo.git sudo -E bash $0"
    echo "Or:     rsync/scp your project files into $APP_DIR and re-run."
    exit 1
  fi
  echo "Cloning $REPO_URL ..."
  sudo -u "$APP_USER" git clone "$REPO_URL" "$APP_DIR"
fi

# Warn if .env not present
echo "[5/9] Checking .env ..."
if [ ! -f "$APP_DIR/.env" ]; then
  echo "WARNING: $APP_DIR/.env not found. You must create it with:"
  echo "  API_ID, API_HASH, SESSION_NAME, DATABASE_URL, ENCRYPTION_KEY,"
  echo "  BOT_TOKEN, ADMIN_ID, SESSION_STRING, ROLE=all, PORT=8080"
  echo "Continuing; the service will fail to start until .env exists."
fi

echo "[6/9] Creating virtualenv and installing requirements ..."
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

echo "[7/9] Writing systemd unit ..."
cat >/etc/systemd/system/jesus-self.service <<'UNIT'
[Unit]
Description=Jesus Self bot (mgmt + selfbots)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=jesus
WorkingDirectory=/opt/jesus-self
EnvironmentFile=-/opt/jesus-self/.env
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONPATH=/opt/jesus-self
ExecStart=/opt/jesus-self/.venv/bin/python -u /opt/jesus-self/start_all.py
Restart=always
RestartSec=5
StandardOutput=append:/opt/jesus-self/bot_out.log
StandardError=append:/opt/jesus-self/bot_err.log

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable jesus-self.service

# Only start if .env exists (otherwise it spams restart)
if [ -f "$APP_DIR/.env" ]; then
  echo "[8/9] Starting service ..."
  systemctl restart jesus-self.service
  sleep 3
  systemctl status jesus-self.service --no-pager || true
else
  echo "[8/9] Skipping start (no .env). Add .env then: systemctl start jesus-self"
fi

echo "[9/9] Installing reclaim-guard cron (Oracle frees idle instances after 7 days <20% CPU) ..."
cat >/etc/cron.d/oracle-reclaim-guard <<'CRON'
# Keep Oracle Always Free instance above the 20% CPU idle threshold.
# Runs a short stress every 6 hours; harmless to the bot.
0 */6 * * * root /usr/bin/stress-ng --cpu 1 --timeout 90s --quiet >/dev/null 2>&1
CRON
chmod 644 /etc/cron.d/oracle-reclaim-guard

# Logrotate for the two bot logs
cat >/etc/logrotate.d/jesus-self <<'LR'
/opt/jesus-self/bot_out.log /opt/jesus-self/bot_err.log {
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
echo ""
echo "Next steps:"
echo "  1) Create /opt/jesus-self/.env with all secrets:"
echo "       sudo -u jesus nano /opt/jesus-self/.env"
echo "  2) Start: sudo systemctl start jesus-self"
echo "  3) Logs:  tail -f /opt/jesus-self/bot_out.log /opt/jesus-self/bot_err.log"
echo "  4) Health: curl http://127.0.0.1:8080/"
echo "========================================================"
