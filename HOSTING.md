# Free Hosting Options for Jesus Self

> Last researched: 2026-12-29. Always verify current terms on the provider's site.

## Revised criteria (user)

1. **Free and permanent** (no expiry).
2. **No credit card** required.
3. **Sleep is acceptable** — an uptime ping (e.g. UptimeRobot / cron-job.org) keeps it awake.
4. Enough RAM for management bot + selfbot + Telethon (observed peak ~580 MB on InstaBox).

## Comparison (no-card hosts, sleep allowed)

| Host | Card? | RAM / CPU | Disk | Sleep | Kept awake by uptime ping? | Verdict |
|------|-------|-----------|------|-------|---------------------------|---------|
| **Hugging Face Spaces** | No | **2 vCPU / 16 GB** | ephemeral 50 GB | 48 h inactivity | ✅ Yes (ping every ~30 min) | **Best no-card fit — 16 GB RAM, permanent** |
| **Render (Free)** | No | 512 MB / 0.1 CPU | ephemeral | 15 min inactivity | ✅ Yes | ⚠️ RAM too low (~580 MB peak → OOM risk) |
| **FreeVPS.edu.pl** | No | 4-Core / 4 GB | 40 GB | none (24/7) | n/a | Community offer, not guaranteed permanent |
| **SnapDeploy** | No | 4 containers, 100 h/mo | ephemeral | n/a | n/a | 100 h/mo too low |
| **Deplexo** | No | 1 app, always-on | ephemeral | none | n/a | Weak specs, unclear permanence |
| **Cloady** | No | 0.5 vCPU / 1 GB | 5 GB | none | n/a | RAM too low |
| **Back4app Containers** | No | 0.25 CPU / 256 MB | ephemeral | n/a | n/a | Too weak |
| **Serv00 / Alwaysdata** | No | 512 MB / 256 MB | 3–5 GB | none | n/a | RAM too low |

## Recommendation

**Hugging Face Spaces** is the best no-card, permanent, sleep-allowed option:

- **2 vCPU / 16 GB RAM** — comfortably above the ~580 MB peak.
- **No credit card**.
- Sleeps after ~48 h of inactivity — an uptime ping every 30 min keeps it awake 24/7.
- **Ephemeral disk is fine**: `SESSION_STRING` / secrets live in Space **Secrets** (persistent), sessions are stored in the database, and `proxies.txt` auto-fetches on boot. Logs are not critical.
- Uses the existing `Dockerfile` (binds `0.0.0.0:$PORT`).

**Render** also works without a card but 512 MB RAM is too tight (InstaBox peaked at ~580 MB).

**FreeVPS.edu.pl** (4C/4 GB, 24/7, no card) is a good backup, but not guaranteed permanent.

## Setup

Generic Debian/Ubuntu VPS:

```bash
sudo apt-get update && sudo apt-get install -y git
sudo git clone https://github.com/Batman2650/jesus-bot.git /opt/jesus-self
cd /opt/jesus-self
sudo bash setup_vps.sh
```

Then fill `/opt/jesus-self/.env` and:

```bash
sudo systemctl restart jesus.service
sudo journalctl -u jesus.service -f
```

### Oracle-specific notes

1. Open ports in **both** the OCI VCN Security List **and** local `iptables` (Oracle images block everything except 22 by default).
2. **Idle reclaim**: Oracle terminates Always Free instances if 7-day avg CPU < 20% and memory < 20%. Run a light keepalive (e.g. `stress-ng --cpu 1 --timeout 60s` every few hours) or a small busy loop.
3. Capacity for A1 (ARM) shapes is often unavailable — retry in a different availability domain or wait.
