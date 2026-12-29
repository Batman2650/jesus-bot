#!/usr/bin/env bash
# ============================================================
# DISABLED — DO NOT INSTALL WARP ON INSTABOX.
#
# InstaBox free plan Terms 2(e) prohibit tunnels and VPN clients.
# Running `warp-svc` (Cloudflare WARP) got the `jesus-self` sandbox
# flagged with a warning email. This script now refuses to run.
#
# Instead:
#   1) Remove WARP if it is installed:
#        sudo systemctl stop warp-svc
#        sudo systemctl disable warp-svc
#        sudo apt-get remove -y cloudflare-warp
#   2) Set TG_PROXY in .env to an allowed HTTP/SOCKS proxy, e.g.
#        TG_PROXY=http://user:pass@proxy-host:port
#   3) Or leave TG_PROXY empty to connect directly.
# ============================================================
set -euo pipefail

echo "[warp] DISABLED: InstaBox free plan forbids VPN/tunnel clients (Terms 2(e))."
echo "[warp] Running warp-svc will get this sandbox paused."
echo "[warp] Use TG_PROXY in .env instead, or connect directly."
exit 1
