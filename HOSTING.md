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
| **Altare** | **No** | **4 GB RAM / 125% CPU** | 15 GB | SSH sandbox (container, no dedicated public IP) | **none (no sleep)** | None (Discord link at signup) | **🏆 Best no-card ≥4 GB — no conditions** |
| **FreeVPS.edu.pl** | No | **4 Ryzen cores / 4 GB DDR5** | 60 GB NVMe | Real VPS (root + SSH) | none | Student `.edu` email or student ID | **🥈 Best for students** |
| **RAW (rawhq)** | **Yes** (now paid) | 2 vCPU / 4 GB | 40 GB SSD | Real VM | none | ❌ **Free tier removed — $9/mo, card required** | ❌ No longer free |
| **Simafri** | No (application) | 2 vCPU / 4 GB | 50 GB | Managed VPS | none | Open-source project + waitlist | Good if you have an OSS project |
| **Oracle Cloud Always Free** | **Yes** (physical) | 4 OCPU / 24 GB ARM | 200 GB | Real VM | idle reclaim | Credit card required | ❌ Needs card |
| Render (Free) | No | 512 MB | ephemeral | Container | 15 min | — | ❌ RAM too low |
| Railway Free | No | 0.5 GB | ephemeral | Container | 5–10 min | $5/mo usage cap | ❌ RAM too low |

## Recommendation

### 🏆 Primary choice: **Altare** — no conditions, 4 GB RAM, no card, no sleep

- **Always Free: 4 GB RAM / 125% CPU (1.25 shared cores) / 15 GB disk / 1 server slot**.
- **No credit card**, no trial, **no expiry** — official FAQ: "There is no trial and no expiry. The Always Free plan stays free."
- **Servers do NOT sleep** when idle — official FAQ.
- **SSH access** (Debian/Ubuntu sandbox). Runs Docker, Python, Node, bots, APIs.
- **No dedicated public IP** — it's a container sandbox, not a full VPS. Fine for a Telegram bot (outbound only); you can still expose ports via the port allocation.
- **Discord account required** at signup. Capacity is crowded — retry if you get "panel is busy" / "no allocations".
- Third-party reviews saw a smaller 0.5 vCPU / 512 MB box in practice — plan for the official 4 GB spec but be aware of variance.
- 🔗 https://altare.gg

### 🥈 Student option: **FreeVPS.edu.pl** — 4 GB DDR5, 4 Ryzen cores

- **4 AMD Ryzen cores / 4 GB DDR5 RAM / 60 GB NVMe / 4 TB bandwidth**.
- Root + SSH, full control panel, 24/7.
- **No credit card** — only a student `.edu` email or student ID.
- Lifetime while student status is active (annual renewal).
- 🔗 https://freevps.edu.pl

### ❌ RAW (rawhq) — no longer free

The free `raw-1` tier was removed. The current npm package (v0.8.1, Sep 2026) states: "Is there a free tier? No. CPU from $9/mo... Card required."

### Other options

- **Simafri** (2 vCPU / 4 GB / 50 GB) — no card, but requires a recognized open-source project + waitlist.
- **Oracle Cloud Always Free** (4 OCPU / 24 GB ARM) — best raw resources, but **requires a physical credit card** (prepaid/virtual rejected).
- **Render / Railway** — 512 MB / 0.5 GB RAM — below the 4 GB requirement.

## Altare setup

1. Sign up at https://altare.gg (no credit card; link your Discord account).
2. Create a server from the console — pick a general-purpose template (Debian/Ubuntu) or a Node/Python runtime.
3. **Allocate the full 4 GB / 125% CPU / 15 GB disk** to your single server slot.
4. Open a terminal (SSH or the web console) and run:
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

> Note: Altare is a **container sandbox** — there is no dedicated public IP. The bot only needs outbound HTTPS to Telegram, so this is fine. If you need a public IP for the `/healthz` panel, use a port allocation or skip it.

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
