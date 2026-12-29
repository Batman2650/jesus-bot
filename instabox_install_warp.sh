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

echo "[warp] Ensuring warp-svc is running..."
sudo systemctl enable --now warp-svc 2>/dev/null || true
sudo systemctl restart warp-svc 2>/dev/null || true
# Wait for the daemon socket to become ready (up to ~30s)
for _i in $(seq 1 30); do
  if sudo warp-cli --accept-tos status >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

# Registration with retries — 'Failed to communicate with the WARP API'
# usually means warp-svc wasn't ready yet or a transient API hiccup.
if ! sudo warp-cli --accept-tos registration show >/dev/null 2>&1; then
  echo "[warp] Registering device (with retries)..."
  _reg_ok=0
  for _try in 1 2 3 4 5; do
    if sudo warp-cli --accept-tos registration new >/dev/null 2>&1; then
      _reg_ok=1
      break
    fi
    echo "[warp] registration attempt $_try failed; retrying in 5s..."
    sleep 5
  done
  if [ "$_reg_ok" -ne 1 ]; then
    # Try a clean re-registration (delete stale state, then new)
    echo "[warp] retrying with registration delete + new..."
    sudo warp-cli --accept-tos registration delete >/dev/null 2>&1 || true
    sleep 2
    sudo warp-cli --accept-tos registration new || true
  fi
fi

echo "[warp] Setting proxy mode on port 40000..."
sudo warp-cli --accept-tos mode proxy || true
sudo warp-cli --accept-tos proxy port 40000 || true
sudo warp-cli --accept-tos connect || true

sleep 3
echo "[warp] Status:"
sudo warp-cli status || true

echo "[warp] Testing SOCKS5 proxy against Telegram..."
if curl -sS -m 10 --socks5-hostname 127.0.0.1:40000 https://api.telegram.org/ -o /dev/null -w 'WARP -> Telegram HTTP %{http_code}\n'; then
  echo "[warp] OK. Now restart the bot: sudo systemctl restart jesus.service"
else
  echo "[warp] WARNING: proxy test failed. Check 'sudo warp-cli status' and try again."
fi
