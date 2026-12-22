#!/usr/bin/env bash
# Safe InstaBox auto-deploy: GitHub -> host, then restart the bot service.
set -Eeuo pipefail
APP_DIR="${APP_DIR:-/data/home/app}"
VENV_DIR="${VENV_DIR:-/data/home/venv}"
SERVICE_NAME="${SERVICE_NAME:-jesus.service}"
REPO="${REPO:-Batman2650/jesus-bot}"
BRANCH="${BRANCH:-main}"
UPDATE_UNIT="jesus-update.service"
TIMER_UNIT="jesus-update.timer"
SUDOERS_FILE="/etc/sudoers.d/jesus-auto-update"
log() { printf '[autodeploy] %s\n' "$*"; }
die() { printf '[autodeploy] ERROR: %s\n' "$*" >&2; exit 1; }
systemctl_bin() { command -v systemctl || die "systemctl not found; systemd is required."; }
check_layout() {
  [[ -d "$APP_DIR/.git" ]] || die "Git checkout not found at $APP_DIR"
  [[ -x "$VENV_DIR/bin/python" ]] || die "Python venv not found at $VENV_DIR/bin/python"
  [[ -x "$VENV_DIR/bin/pip" ]] || die "pip missing from $VENV_DIR"
  [[ -f "$APP_DIR/.env" && -w "$APP_DIR/.env" ]] || die ".env missing or not writable by the app owner."
  [[ -f "$APP_DIR/requirements.txt" ]] || die "$APP_DIR/requirements.txt is missing."
  [[ -w "$APP_DIR/.git" ]] || die "Current user cannot write to $APP_DIR/.git. Run as the app owner."
  command -v curl >/dev/null 2>&1 || die "curl is required for the deployment health check."
  command -v flock >/dev/null 2>&1 || die "flock is required to prevent concurrent deployments."
}
health_check() {
  local port
  port="${PORT:-$(awk -F= '$1 == "PORT" {gsub(/\r/, "", $2); print $2; exit}' "$APP_DIR/.env" 2>/dev/null || true)}"
  port="${port:-8080}"
  [[ "$port" =~ ^[0-9]{1,5}$ ]] || port=8080
  (( port >= 1 && port <= 65535 )) || port=8080
  curl -fsS --max-time 6 "http://127.0.0.1:${port}/" >/dev/null
}
restart_bot() {
  local ctl
  ctl="$(systemctl_bin)"
  sudo -n "$ctl" restart "$SERVICE_NAME" || return 1
  for _ in {1..30}; do
    sleep 2
    if sudo -n "$ctl" is-active --quiet "$SERVICE_NAME" && health_check; then
      log "Service active and HTTP health check passed."
      return 0
    fi
  done
  sudo -n "$ctl" status "$SERVICE_NAME" --no-pager || true
  return 1
}
rollback_release() {
  local previous_head="$1"
  log "Restoring previous code revision $previous_head"
  git -C "$APP_DIR" reset --hard "$previous_head" || die "Could not restore previous Git revision."
  if [[ -f "$APP_DIR/requirements.txt" ]]; then
    "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --no-input -q -r "$APP_DIR/requirements.txt" || true
  fi
  restart_bot || log "WARNING: previous code restored, but service did not report active."
}
run_update() {
  local ctl current_branch old_head new_head
  ctl="$(systemctl_bin)"
  check_layout
  exec 9>"/tmp/jesus-autodeploy.lock"
  flock -n 9 || { log "Another deployment is already running; skipping this tick."; return 0; }
  cd "$APP_DIR"
  [[ -z "$(git status --porcelain)" ]] || die "Host checkout has local or untracked changes; refusing to overwrite them."
  current_branch="$(git branch --show-current)"
  [[ "$current_branch" == "$BRANCH" ]] || die "Checkout is on '$current_branch', expected '$BRANCH'."
  if ! git diff --quiet || ! git diff --cached --quiet; then
    die "Tracked local changes exist; refusing to overwrite them."
  fi
  log "Fetching origin/$BRANCH"
  git fetch --prune origin "$BRANCH"
  old_head="$(git rev-parse HEAD)"
  new_head="$(git rev-parse "origin/$BRANCH^{commit}")"
  if [[ "$old_head" == "$new_head" ]]; then
    log "Already up to date at ${old_head:0:12}"
    if ! sudo -n "$ctl" is-active --quiet "$SERVICE_NAME"; then
      log "Bot service is inactive; attempting recovery restart."
      restart_bot || die "Could not restart $SERVICE_NAME."
    fi
    return 0
  fi
  log "Fast-forwarding ${old_head:0:12} -> ${new_head:0:12}"
  git merge --ff-only "$new_head" || die "Fast-forward failed; no forced reset was attempted."
  if [[ -f "$APP_DIR/tools/check_syntax.py" ]] && ! "$VENV_DIR/bin/python" "$APP_DIR/tools/check_syntax.py"; then
    rollback_release "$old_head"
    die "Python syntax validation failed; code was rolled back."
  fi
  if ! "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --no-input -q -r "$APP_DIR/requirements.txt"; then
    rollback_release "$old_head"
    die "Dependency installation failed; code was rolled back."
  fi
  if ! restart_bot; then
    rollback_release "$old_head"
    die "Service did not become active; code was rolled back."
  fi
  log "Deployment successful: $(git rev-parse --short HEAD); $SERVICE_NAME is active."
}
install_auto_update() {
  local run_user ctl sudoers_tmp app_owner
  [[ "$(id -u)" -ne 0 ]] || die "Run as the normal InstaBox app user, without sudo."
  run_user="$(id -un)"
  ctl="$(systemctl_bin)"
  check_layout
  app_owner="$(stat -c '%U' "$APP_DIR")"
  [[ "$app_owner" == "$run_user" ]] || die "App directory owner is '$app_owner', but you are '$run_user'. Run installation as the app directory owner."
  [[ -f "$APP_DIR/instabox_autodeploy.sh" ]] || die "The deployment script is missing from $APP_DIR. Update the host checkout first."
  echo "[autodeploy] sudo authentication required: enter the Linux password for user '$run_user'. Input is hidden while typing."
  sudo -v || die "sudo access is required for systemd installation. If your password is unavailable, ask the host administrator to grant this account sudo permission."
  sudo "$ctl" cat "$SERVICE_NAME" >/dev/null 2>&1 || die "Systemd service '$SERVICE_NAME' was not found."
  command -v visudo >/dev/null 2>&1 || die "visudo is required."
  sudoers_tmp="$(mktemp)"
  printf '%s ALL=(root) NOPASSWD: %s restart %s, %s is-active --quiet %s\n' \
    "$run_user" "$ctl" "$SERVICE_NAME" "$ctl" "$SERVICE_NAME" > "$sudoers_tmp"
  if ! sudo visudo -cf "$sudoers_tmp"; then
    rm -f "$sudoers_tmp"
    die "Generated sudoers rule failed validation."
  fi
  sudo install -o root -g root -m 0440 "$sudoers_tmp" "$SUDOERS_FILE"
  rm -f "$sudoers_tmp"
  sudo visudo -c >/dev/null || die "Sudoers validation failed after installation."

  # Stop the previous implementation before replacing its units.
  sudo "$ctl" disable --now "$TIMER_UNIT" >/dev/null 2>&1 || true
  sudo "$ctl" stop "$UPDATE_UNIT" >/dev/null 2>&1 || true

  sudo tee "/etc/systemd/system/$UPDATE_UNIT" >/dev/null <<UNIT
[Unit]
Description=Safely sync Jesus Self from GitHub and restart the bot
Wants=network-online.target
After=network-online.target
[Service]
Type=oneshot
User=$run_user
WorkingDirectory=$APP_DIR
Environment=APP_DIR=$APP_DIR
Environment=VENV_DIR=$VENV_DIR
Environment=SERVICE_NAME=$SERVICE_NAME
Environment=REPO=$REPO
Environment=BRANCH=$BRANCH
TimeoutStartSec=900
ExecStart=/bin/bash $APP_DIR/instabox_autodeploy.sh update
UNIT
  sudo tee "/etc/systemd/system/$TIMER_UNIT" >/dev/null <<UNIT
[Unit]
Description=Check GitHub for Jesus Self updates every two minutes
[Timer]
OnBootSec=60
OnUnitActiveSec=120
Persistent=true
Unit=$UPDATE_UNIT
[Install]
WantedBy=timers.target
UNIT
  sudo "$ctl" daemon-reload

  # Disable the older in-process updater. The systemd updater is now the sole deploy path.
  if grep -q '^AUTO_UPDATE=' "$APP_DIR/.env"; then
    sed -i 's/^AUTO_UPDATE=.*/AUTO_UPDATE=0/' "$APP_DIR/.env"
  else
    printf '\nAUTO_UPDATE=0\n' >> "$APP_DIR/.env"
  fi

  sudo "$ctl" enable --now "$TIMER_UNIT"
  restart_bot || die "Bot did not pass its post-install restart and HTTP health check."
  sudo "$ctl" start "$UPDATE_UNIT" || die "Initial update check failed."
  log "Installation complete. GitHub is checked every 2 minutes; AUTO_UPDATE in the bot process is disabled to prevent competing Git resets."
  sudo "$ctl" list-timers "$TIMER_UNIT" --no-pager || true
}
show_status() {
  local ctl
  ctl="$(systemctl_bin)"
  sudo "$ctl" status "$SERVICE_NAME" --no-pager || true
  printf '\n--- auto-update timer ---\n'
  sudo "$ctl" list-timers "$TIMER_UNIT" --no-pager || true
  printf '\n--- updater log ---\n'
  sudo journalctl -u "$UPDATE_UNIT" -n 40 --no-pager -l || true
}
case "${1:-}" in
  install) install_auto_update ;;
  update) run_update ;;
  now) sudo "$(systemctl_bin)" start "$UPDATE_UNIT" ;;
  status) show_status ;;
  *) echo "Usage: bash instabox_autodeploy.sh <install|update|now|status>" >&2; exit 2 ;;
esac
