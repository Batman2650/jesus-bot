# Free Hosting Options for Jesus Self

> Last researched: 2026-12-29. Always verify current terms on the provider's site.

## Revised criteria (user)

1. **Free and permanent** (no expiry).
2. **No credit card** required.
3. **Sleep is acceptable** — an uptime ping (e.g. UptimeRobot / cron-job.org) keeps it awake.
4. Enough RAM for management bot + selfbot + Telethon (observed peak ~580 MB on InstaBox).

## Comparison (no-card hosts, sleep allowed)

> **2026 update:** Hugging Face Docker/Gradio Spaces now require a **paid plan** to create — no longer free. Removed from the list.

| Host | Card? | RAM / CPU | Disk | Sleep | Kept awake by uptime ping? | Verdict |
|------|-------|-----------|------|-------|---------------------------|---------|
| **Render (Free)** | No | 512 MB / 0.1 CPU | ephemeral | 15 min inactivity | ✅ Yes | **Best no-card permanent — 750 h/month = 24/7** |
| **SnapDeploy** | No | 512 MB / 0.25 vCPU | ephemeral | 15 min | ✅ Yes | ⚠️ Only 100 h/month (≈4 days) |
| **Railway (Free)** | No | 0.5 GB / 1 vCPU | ephemeral | 5–10 min | ✅ Yes | ⚠️ $5/month usage cap |
| **Back4App Containers** | No | 256 MB / 0.25 CPU | ephemeral | ~60 min | n/a | Too weak |
| **FreeVPS.edu.pl** | No | 4-Core / 4 GB | 40 GB | none (24/7) | n/a | Community offer, not guaranteed permanent |

## Recommendation

**Render (Free)** is the best no-card, permanent, sleep-allowed option:

- **750 free instance-hours per month** — 744 h is a full 24/7 month, so it fits exactly.
- **No credit card required** (official docs: if you exceed bandwidth without a payment method, Render suspends free services — no card needed).
- Sleeps after 15 min idle — an uptime ping every 5–10 min keeps it awake 24/7.
- **Ephemeral disk is fine**: `SESSION_STRING` / secrets live in **Environment Variables** (persistent), sessions are stored in the database, `proxies.txt` auto-fetches on boot.
- Uses the existing `Dockerfile` (binds `0.0.0.0:$PORT`).

**Caveat — 512 MB RAM.** Observed peak on InstaBox was ~580 MB. On Render it may OOM at peak. Mitigations: keep the selfbot idle, disable heavy plugins (voiceplay), and monitor the Render logs.

**SnapDeploy** (100 h/month) and **Railway Free** ($5/month) are too capped for 24/7.

**FreeVPS.edu.pl** (4C/4 GB, 24/7, no card) is a good backup, but not guaranteed permanent.

## Render setup (no card)

1. Sign up at https://dashboard.render.com/register (no card).
2. **New → Web Service** → connect your GitHub repo.
3. **Runtime**: Docker (uses the repo's `Dockerfile`).
4. **Instance type**: **Free**.
5. **Environment variables** (Settings → Environment):
   - `API_ID`, `API_HASH`, `SESSION_STRING`, `BOT_TOKEN`, `ADMIN_ID`, `DATABASE_URL`, `ENCRYPTION_KEY`, `ROLE=all`
   - `PORT` is injected by Render automatically.
6. Deploy. Render builds the Dockerfile and starts `start_all.py`.
7. **Uptime ping**: add a free monitor on https://uptimerobot.com or https://cron-job.org pointing at `https://<your-service>.onrender.com/healthz` every 5–10 minutes to prevent spin-down.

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
