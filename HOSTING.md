# Free Hosting Options for Jesus Self

> Last researched: 2026-12-29. Always verify current terms on the provider's site.

## Criteria

1. **Free and permanent** (no expiry).
2. **No credit card** required.
3. **High resources** — enough RAM for management bot + selfbot + Telethon (observed peak ~580 MB on InstaBox).
4. Sleep is acceptable (uptime ping can keep it awake), but high RAM/CPU is the priority.

## Comparison (no-card hosts, ≥4 GB RAM)

> Criteria: **permanent**, **no credit card**, **≥4 GB RAM**, sleep is acceptable.

| Host | Card? | RAM / CPU | Disk | Type | Sleep | Conditions | Verdict |
|------|-------|-----------|------|------|-------|------------|---------|
| **Vertex Nodes** | **No** | **4 GB RAM / 2 vCores (KVM VPS)** + **6 GB RAM / 200% CPU (Docker container)** | **50 GB** | **Real KVM VPS (root + SSH + Ubuntu/Debian) + Pterodactyl Docker** | none | **Discord login; free tier is IPv6-only** (IPv4 costs 2,500 BOLTs) | **🏆 Best new option — real VM + Docker, no card** |
| **FreeVPS.edu.pl** | **No** | **4 Ryzen cores / 4 GB DDR5** | 60 GB NVMe | **Real KVM VPS (root + SSH + IPv4/IPv6)** | none | **Student `.edu` email or student ID** | **🥈 Best for students** |
| **Altare** | **No** | **4 GB RAM / 125% CPU** | 15 GB | **Container sandbox** (SSH, **no Docker**, 1 SSH port, shared IP) | **none (no sleep)** | **Mobile device verification required**; terms forbid proxy/VPN | ❌ Rejected by user (mobile verification) |
| **Simafri** | No (application) | 2 vCPU / 4 GB | 50 GB | Managed VPS | none | Open-source project + waitlist | Good if you have an OSS project |
| **Azure for Students** | **No** | 1 GB (B1s) | 64 GB | Real VM | none | Student `.edu` email; **$100 credit** | 12 months, renewable |
| **DartNode Open Source** | No | 1 vCPU / 1 GB | 10 GB | Real VM | none | GitHub repo 1000+ stars | Too low RAM |
| **RAW (rawhq)** | **Yes** (now paid) | 2 vCPU / 4 GB | 40 GB SSD | Real VM | none | ❌ **Free tier removed — $9/mo, card required** | ❌ No longer free |
| **Simafri** | No (application) | 2 vCPU / 4 GB | 50 GB | Managed VPS | none | Open-source project + waitlist | Good if you have an OSS project |
| **Oracle Cloud Always Free** | **Yes** (physical) | 4 OCPU / 24 GB ARM | 200 GB | Real VM | idle reclaim | Credit card required | ❌ Needs card |
| Render (Free) | No | 512 MB | ephemeral | Container | 15 min | — | ❌ RAM too low |
| Railway Free | No | 0.5 GB | ephemeral | Container | 5–10 min | $5/mo usage cap | ❌ RAM too low |

## Recommendation

### 🏆 Primary choice (new): **Vertex Nodes** — 4 GB KVM VPS + 6 GB Docker, no card

- **Free tier gives BOTH** (the dashboard button is **"Deploy VPS"** — that is the right one):
  - **KVM VPS**: 4 GB RAM / 2 vCores / 50 GB disk — full root SSH, Ubuntu 24.04/22.04, Debian 13/12, CentOS Stream.
  - **Docker container** (Pterodactyl): 6 GB RAM / 200% shared CPU / 50 GB disk — one-click Node.js, Python, Bun, NGINX, Minecraft.
- **Discord login**, **no credit card required**.
- Nodes: Los Angeles, Chicago, Amsterdam (capacity-based).
- No fixed free-tier end date (official has not announced a cutoff).
- **⚠️ Free network is IPv6-only.** Public IPv4 costs 2,500 BOLTs (paid credits). For a Telegram bot that only makes outbound connections, IPv6 is often fine — verify your host has IPv6. If not, use Cloudflare Tunnel (cloudflared) or buy IPv4.
- 🔗 https://vertexnodes.top/
- Console: https://dash.vertexnodes.top

### 🥈 Student option: **FreeVPS.edu.pl** — real VPS, 4 GB DDR5, full control

- **4 AMD Ryzen cores / 4 GB DDR5 RAM / 60 GB NVMe / 4 TB bandwidth**.
- **Real KVM VPS** with **root**, **SSH**, **dedicated IPv4 + IPv6**, full control panel.
- **No credit card** — only a student `.edu` email or student ID.
- Lifetime while student status is active (annual renewal).
- Works perfectly with `setup_vps.sh` (systemd, root, full Linux).
- GitHub deploy: `git clone` + `setup_vps.sh` — fully controllable.
- 🔗 https://freevps.edu.pl

### 🥈 Fallback: **Altare** — 4 GB RAM, no card, no sleep (needs mobile verification)

- **Always Free: 4 GB RAM / 125% CPU (1.25 shared cores) / 15 GB disk / 1 server slot**.
- **No credit card**, no trial, **no expiry** — official FAQ: "There is no trial and no expiry. The Always Free plan stays free."
- **Servers do NOT sleep** when idle — official FAQ.
- **SSH access** (Debian/Ubuntu container sandbox).
- **⚠️ NEW: Mobile device verification required for free hosting.** The Apps page says: "To host for free, link the Altare app on Android or verify on your iPhone or iPad." Without it, you must buy Bolts/a plan to unlock hosting. This is a blocker if you cannot/won't install the mobile app.
- **Limitations to know (important):** it's a **container sandbox**, not a full VPS — **Docker cannot run on it**, **only 1 SSH port**, **shared IP (no dedicated public IP)**, and **terms forbid hosting a proxy/VPN** . Client-side MTProxy use for Telegram should be fine, but read the terms.
- **Setup note:** no systemd — run `start_all.py` directly with `nohup`/`screen`/`tmux` instead of `setup_vps.sh`.
- **Discord account required** at signup. Capacity is crowded — retry if you get "panel is busy" / "no allocations".
- 🔗 https://altare.gg

### ❌ RAW (rawhq) — no longer free

The free `raw-1` tier was removed. The current npm package (v0.8.1, Sep 2026) states: "Is there a free tier? No. CPU from $9/mo... Card required."

### Other options

- **Simafri** (2 vCPU / 4 GB / 50 GB) — no card, but requires a recognized open-source project + waitlist.
- **Azure for Students** — $100 credit + free B1s VPS (1 GB), no card, student `.edu` email, 12 months renewable.
- **Oracle Cloud Always Free** (4 OCPU / 24 GB ARM) — best raw resources, but **requires a physical credit card** (prepaid/virtual rejected).
- **Render / Railway** — 512 MB / 0.5 GB RAM — below the 4 GB requirement.

## FreeVPS.edu.pl setup (recommended)

1. Sign up at https://freevps.edu.pl with your **student `.edu` email** (or upload a student ID).
2. Choose a region and OS (Ubuntu 22.04 / Debian 12).
3. Provisioning takes under 60 seconds — you get SSH credentials instantly.
4. SSH in and run:
   ```bash
   sudo apt-get update && sudo apt-get install -y git
   sudo git clone https://github.com/Batman2650/jesus-bot.git /opt/jesus-self
   cd /opt/jesus-self
   sudo bash setup_vps.sh
   ```
5. Fill `/opt/jesus-self/.env` and restart:
   ```bash
   sudo systemctl restart jesus.service
   sudo journalctl -u jesus.service -f
   ```
6. **Renewal**: renew manually every 30 days in the dashboard to avoid hibernation.

## Altare setup (no-conditions fallback)

1. Sign up at https://altare.gg (no card; link Discord).
2. Create a Sandbox (Debian/Ubuntu), allocate the full 4 GB / 125% CPU / 15 GB disk.
3. SSH in and run:
   ```bash
   sudo apt-get update && sudo apt-get install -y git
   sudo git clone https://github.com/Batman2650/jesus-bot.git /opt/jesus-self
   cd /opt/jesus-self
   sudo bash setup_vps.sh
   ```
4. Fill `.env` and start.

> **Altare caveats:** container sandbox (no Docker, 1 SSH port, no dedicated public IP), terms forbid hosting proxy/VPN. For a Telegram bot using an MTProxy **client**, this should be fine, but read the terms.

## Generic VPS setup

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
