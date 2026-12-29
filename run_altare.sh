#!/usr/bin/env bash
# ============================================================
# run_altare.sh — Start Jesus Self on Altare (container sandbox,
# no systemd). Uses nohup + a small watchdog loop so the bot
# restarts if it crashes, since systemd is not available.
#
# Altare console only has "Create app" (not "Create server") — the app
# IS the Linux sandbox. Pick the Python template, allocate 4 GB RAM,
# then open the console/SSH and `git clone` the repo.
# Altare has NO GitHub integration — clone over SSH:
#   git clone https://github.com/Batman2650/jesus-bot.git
#
# Usage (from the repo dir):
#   bash run_altare.sh
#   bash run_altare.sh stop
#   bash run_altare.sh status
#   bash run_altare.sh logs
# ============================================================
set -Eeuo pipefail

APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$APP_DIR/.jesus.pid"
LOG_OUT="$APP_DIR/bot_out.log"
LOG_ERR="$APP_DIR/bot_err.log"
PY=""

for cand in "$APP_DIR/.venv/bin/python" "$APP_DIR/venv/bin/python" "$(command -v python3 || true)"; do
  if [ -n "$cand" ] && [ -x "$cand" ]; then
    PY="$cand"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "ERROR: no Python interpreter found." >&2
  exit 1
fi

cd "$APP_DIR"

case "${1:-start}" in
  start)
    if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      echo "Already running (PID $(cat "$PID_FILE")). Use 'stop' first."
      exit 0
    fi
    echo "Starting Jesus Self on Altare (no systemd)..."
    nohup bash -c '
      while true; do
        "'"$PY"'" -u "'"$APP_DIR"'/start_all.py" >> "'"$LOG_OUT"'" 2>> "'"$LOG_ERR"'"
        echo "[watchdog] process exited ($?), restarting in 5s..." >> "'"$LOG_ERR"'"
        sleep 5
      done
    ' >/dev/null 2>&1 &
    echo $! > "$PID_FILE"
    echo "Started. PID: $(cat "$PID_FILE")"
    echo "Logs: tail -f $LOG_OUT $LOG_ERR"
    ;;
  stop)
    if [ -f "$PID_FILE" ]; then
      PID="$(cat "$PID_FILE")"
      kill "$PID" 2>/dev/null || true
      # Also kill the child start_all.py and the watchdog loop
      pkill -P "$PID" 2>/dev/null || true
      rm -f "$PID_FILE"
      echo "Stopped."
    else
      echo "Not running."
    fi
    ;;
  status)
    if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      echo "Running (PID $(cat "$PID_FILE"))."
    else
      echo "Not running."
    fi
    ;;
  logs)
    tail -f "$LOG_OUT" "$LOG_ERR"
    ;;
  *)
    echo "Usage: bash run_altare.sh {start|stop|status|logs}" >&2
    exit 2
    ;;
esac
