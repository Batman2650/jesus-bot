#!/usr/bin/env bash
# ============================================================
# Set PANEL_PUBLIC_URL in /data/home/app/.env and restart the bot.
#
# Usage:
#   bash instabox_set_public_url.sh https://8080-jesus-self.instabox.tech
# ============================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/data/home/app}"
SERVICE_NAME="${SERVICE_NAME:-jesus.service}"
ENV_FILE="$APP_DIR/.env"

URL="${1:-}"
if [ -z "$URL" ]; then
  echo "Usage: bash instabox_set_public_url.sh <public-url>"
  exit 1
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: $ENV_FILE not found"
  exit 1
fi

# Remove trailing slash for consistency
URL="${URL%/}"

if grep -q '^PANEL_PUBLIC_URL=' "$ENV_FILE"; then
  sed -i "s|^PANEL_PUBLIC_URL=.*|PANEL_PUBLIC_URL=${URL}|" "$ENV_FILE"
else
  printf '\nPANEL_PUBLIC_URL=%s\n' "$URL" >> "$ENV_FILE"
fi

echo "PANEL_PUBLIC_URL set to: $URL"
echo "Restarting $SERVICE_NAME ..."
sudo systemctl restart "$SERVICE_NAME"
sleep 5
sudo systemctl status "$SERVICE_NAME" --no-pager | head -n 20
