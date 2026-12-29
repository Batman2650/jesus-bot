#!/usr/bin/env bash
# ============================================================
# instabox_setup_proxies.sh — One-shot setup on InstaBox:
#   1) Fetch MTProto proxies from @iRoProxy and @iProxyem into proxies.txt
#   2) Install a systemd timer that re-fetches every 30 minutes
#   3) Ensure jesus.service restarts on any crash (Restart=always)
#
# Usage (as the app user, from the repo dir):
#   bash instabox_setup_proxies.sh
# ============================================================
set -Eeuo pipefail

APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="${SERVICE_NAME:-jesus.service}"
TIMER_NAME="jesus-proxies.timer"
UNIT_NAME="jesus-proxies.service"

log() { printf '[setup-proxies] %s\n' "$*"; }
die() { printf '[setup-proxies] ERROR: %s\n' "$*" >&2; exit 1; }

cd "$APP_DIR"

# ── 1) Find a usable Python interpreter ────────────────────────────────
PY=""
for cand in \
  "$APP_DIR/.venv/bin/python" \
  "$APP_DIR/venv/bin/python" \
  "/data/home/venv/bin/python" \
  "$(command -v python3 || true)" \
  "$(command -v python || true)"; do
  if [ -n "$cand" ] && [ -x "$cand" ]; then
    PY="$cand"
    break
  fi
done
[ -n "$PY" ] || die "No Python interpreter found. Install python3 (sudo apt-get install -y python3 python3-venv)."
log "Using Python: $PY"

# ── 2) Run fetch_proxies.py once ──────────────────────────────────────
log "Fetching proxies from @iRoProxy and @iProxyem ..."
if "$PY" "$APP_DIR/fetch_proxies.py"; then
  log "Proxies fetched. Lines in proxies.txt: $(wc -l < proxies.txt 2>/dev/null || echo 0)"
else
  log "WARNING: fetch_proxies.py failed (bot will still use any existing proxies.txt)"
fi

# ── 3) Install systemd timer to re-fetch every 30 minutes ─────────────
SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  SUDO="sudo"
fi

$SUDO tee "/etc/systemd/system/$UNIT_NAME" >/dev/null <<UNIT
[Unit]
Description=Fetch fresh MTProto proxies for Jesus Self
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$APP_DIR
EnvironmentFile=-$APP_DIR/.env
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONPATH=$APP_DIR
ExecStart=$PY $APP_DIR/fetch_proxies.py
TimeoutStartSec=300
UNIT

$SUDO tee "/etc/systemd/system/$TIMER_NAME" >/dev/null <<UNIT
[Unit]
Description=Refresh MTProto proxies every 30 minutes

[Timer]
OnBootSec=60
OnUnitActiveSec=1800
Persistent=true
Unit=$UNIT_NAME

[Install]
WantedBy=timers.target
UNIT

$SUDO systemctl daemon-reload
$SUDO systemctl enable --now "$TIMER_NAME"
log "Timer installed: $TIMER_NAME (every 30 minutes)"

# ── 4) Ensure jesus.service restarts on any crash ─────────────────────
if $SUDO systemctl cat "$SERVICE_NAME" >/dev/null 2>&1; then
  $SUDO mkdir -p "/etc/systemd/system/$SERVICE_NAME.d"
  $SUDO tee "/etc/systemd/system/$SERVICE_NAME.d/restart.conf" >/dev/null <<UNIT
[Service]
Restart=always
RestartSec=5
UNIT
  $SUDO systemctl daemon-reload
  log "Restart=always override installed for $SERVICE_NAME"
fi

# ── 5) Restart the bot so it picks up the new proxies ─────────────────
if $SUDO systemctl is-active --quiet "$SERVICE_NAME"; then
  $SUDO systemctl restart "$SERVICE_NAME"
  sleep 3
  $SUDO systemctl status "$SERVICE_NAME" --no-pager -l | head -20 || true
else
  $SUDO systemctl start "$SERVICE_NAME" || true
fi

log "DONE.\n"
log "Verify:"
log "  systemctl list-timers $TIMER_NAME --no-pager"
log "  systemctl is-active $SERVICE_NAME"
log "  tail -n 20 proxies.txt"
log "  sudo journalctl -u $SERVICE_NAME -n 30 --no-pager"
