#!/usr/bin/env bash
# ============================================================
# Install Cloudflare WARP in proxy mode on InstaBox.
# WARP exposes a local SOCKS5 proxy at 127.0.0.1:40000 which
# the bot auto-detects (see selfbot/auto_proxy.py).
#
# Usage: bash instabox_install_warp.sh
# ============================================================
set -euo pipefail

if command -v warp-cli >/dev/null 2>&1; then
  echo "[warp] warp-cli already installed."
else
  echo "[warp] Installing Cloudflare WARP client..."
  sudo apt-get update -y
  sudo apt-get install -y curl gnupg lsb-release ca-certificates

  curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg \
    | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg

  # Use the Debian codename; fall back to bookworm if the repo has no entry.
  CODENAME="$(. /etc/os-release && echo "${VERSION_CODENAME:-bookworm}")"
  if ! curl -fsSL "https://pkg.cloudflareclient.com/dists/${CODENAME}/Release" >/dev/null 2>&1; then
    CODENAME="bookworm"
  fi
  echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ ${CODENAME} main" \
    | sudo tee /etc/apt/sources.list.d/cloudflare-client.list >/dev/null

  sudo apt-get update -y
  sudo apt-get install -y cloudflare-warp
fi

if ! sudo warp-cli registration show >/dev/null 2>&1; then
  echo "[warp] Registering device..."
  sudo warp-cli registration new
fi

echo "[warp] Setting proxy mode on port 40000..."
sudo warp-cli mode proxy
sudo warp-cli proxy port 40000
sudo warp-cli connect

sleep 3
echo "[warp] Status:"
sudo warp-cli status || true

echo "[warp] Testing SOCKS5 proxy against Telegram..."
if curl -sS -m 10 --socks5-hostname 127.0.0.1:40000 https://api.telegram.org/ -o /dev/null -w 'WARP -> Telegram HTTP %{http_code}\n'; then
  echo "[warp] OK. Now restart the bot: sudo systemctl restart jesus.service"
else
  echo "[warp] WARNING: proxy test failed. Check 'sudo warp-cli status' and try again."
fi
