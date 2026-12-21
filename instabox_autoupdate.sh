#!/usr/bin/env bash
# ============================================================
# InstaBox host helper: install/update the bot and keep it synced
# with GitHub every 2 minutes (auto-deploy on push).
#
# Usage on the InstaBox web terminal (user must already be logged in to gh):
#   bash instabox_autoupdate.sh install
#   bash instabox_autoupdate.sh now
#   bash instabox_autoupdate.sh status
# ============================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/data/home/app}"
VENV_DIR="${VENV_DIR:-/data/home/venv}"
SERVICE_NAME="${SERVICE_NAME:-jesus.service}"
REPO="${REPO:-Batman2650/jesus-bot}"
BRANCH="${BRANCH:-main}"
UPDATE_SCRIPT="/usr/local/bin/jesus-update.sh"

usage() {
  echo "Usage: bash instabox_autoupdate.sh <install|now|status>"
  exit 1
}

cmd="${1:-}"
[ -n "$cmd" ] || usage

update_once() {
  echo "[update] $(date -Is) syncing $REPO@$BRANCH -> $APP_DIR"
  if [ ! -d "$APP_DIR/.git" ]; then
    echo "[update] ERROR: $APP_DIR/.git not found. Clone first:"
    echo "  gh repo clone $REPO $APP_DIR"
    return 1
  fi
  cd "$APP_DIR"
  OLD_HEAD="$(git rev-parse HEAD 2>/dev/null || true)"
  git fetch --prune origin "$BRANCH"
  NEW_HEAD="$(git rev-parse "origin/$BRANCH")"
  if [ "$OLD_HEAD" = "$NEW_HEAD" ]; then
    echo "[update] already up to date"
    return 0
  fi
  git reset --hard "$NEW_HEAD"

  if [ -x "$VENV_DIR/bin/pip" ] && [ -f requirements.txt ]; then
    "$VENV_DIR/bin/pip" install --no-cache-dir -q -r requirements.txt
  fi

  if [ -f .env ] && [ -x "$VENV_DIR/bin/python" ]; then
    sudo systemctl restart "$SERVICE_NAME"
    echo "[update] service $SERVICE_NAME restarted"
  else
    echo "[update] WARNING: .env or venv python missing; not restarting service"
  fi
}

case "$cmd" in
  install)
    echo "[1/4] Installing jesus-update.sh ..."
    sudo tee "$UPDATE_SCRIPT" >/dev/null <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
APP_DIR="${APP_DIR:-/data/home/app}"
VENV_DIR="${VENV_DIR:-/data/home/venv}"
SERVICE_NAME="${SERVICE_NAME:-jesus.service}"
BRANCH="${BRANCH:-main}"
cd "$APP_DIR"
OLD_HEAD="$(git rev-parse HEAD 2>/dev/null || true)"
git fetch --prune origin "$BRANCH"
NEW_HEAD="$(git rev-parse "origin/$BRANCH")"
if [ "$OLD_HEAD" = "$NEW_HEAD" ]; then
  exit 0
fi
git reset --hard "$NEW_HEAD"
if [ -x "$VENV_DIR/bin/pip" ] && [ -f requirements.txt ]; then
  "$VENV_DIR/bin/pip" install --no-cache-dir -q -r requirements.txt
fi
if [ -f .env ] && [ -x "$VENV_DIR/bin/python" ]; then
  sudo systemctl restart "$SERVICE_NAME"
fi
echo "$(date -Is) update done ($OLD_HEAD -> $NEW_HEAD)"
EOF
    sudo chmod 755 "$UPDATE_SCRIPT"

    echo "[2/4] Creating systemd service + timer ..."
    sudo tee /etc/systemd/system/jesus-update.service >/dev/null <<EOF
[Unit]
Description=Sync Jesus Self from GitHub
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=user
WorkingDirectory=$APP_DIR
ExecStart=$UPDATE_SCRIPT
EOF

    sudo tee /etc/systemd/system/jesus-update.timer >/dev/null <<EOF
[Unit]
Description=Run Jesus Self auto-update every 2 minutes

[Timer]
OnBootSec=60
OnUnitActiveSec=120
Unit=jesus-update.service

[Install]
WantedBy=timers.target
EOF

    echo "[3/4] Enabling timer ..."
    sudo systemctl daemon-reload
    sudo systemctl enable --now jesus-update.timer

    echo "[4/4] Done. Current timer:"
    sudo systemctl list-timers jesus-update.timer --no-pager || true
    ;;
  now)
    update_once
    ;;
  status)
    sudo systemctl status "$SERVICE_NAME" --no-pager || true
    echo "----"
    sudo systemctl list-timers jesus-update.timer --no-pager || true
    echo "----"
    journalctl -u "$SERVICE_NAME" -n 30 --no-pager -l || true
    ;;
  *)
    usage
    ;;
esac
