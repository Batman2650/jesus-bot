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
| **RAW (rawhq)** | **No** | **2 vCPU / 4 GB** | **40 GB SSD** | **Real Linux VM (root + SSH + public IPv4)** | none | None | **🏆 Best overall — no conditions** |
| **FreeVPS.edu.pl** | No | **4 Ryzen cores / 4 GB DDR5** | 60 GB NVMe | Real VPS (root + SSH) | none | Student `.edu` email or student ID | **🥈 Best for students** |
| **Altare** | No | **6 GB RAM / 150% CPU** | n/a | Cloud VM | none | Up to 4 servers per team | **🥉 Highest RAM (6 GB)** |
| **Simafri** | No (application) | 2 vCPU / 4 GB | 50 GB | Managed VPS | none | Open-source project + waitlist | Good if you have an OSS project |
| **Oracle Cloud Always Free** | **Yes** (physical) | 4 OCPU / 24 GB ARM | 200 GB | Real VM | idle reclaim | Credit card required | ❌ Needs card |
| Render (Free) | No | 512 MB | ephemeral | Container | 15 min | — | ❌ RAM too low |
| Railway Free | No | 0.5 GB | ephemeral | Container | 5–10 min | $5/mo usage cap | ❌ RAM too low |

## Recommendation

### 🏆 Primary choice: **RAW (rawhq)** — no conditions, 4 GB RAM, real VM

- **Free forever tier: 2 vCPU / 4 GB RAM / 40 GB SSD** — meets the ≥4 GB requirement.
- **Real Linux VM** (Ubuntu 24.04) with **root**, **public IPv4 + IPv6**, **SSH** — not a container.
- **No credit card**, no trial, no student email, no application.
- **No sleep** (24/7), no egress fees.
- Regions: EU (Nuremberg/Helsinki), US (Ashburn/Hillsboro), Singapore.
- Works directly with `setup_vps.sh`.
- Deploy: `npm install -g rawhq && raw init && raw deploy --type raw-free --region eu`.
- 🔗 https://rawhq.com

### 🥈 Student option: **FreeVPS.edu.pl** — 4 GB DDR5, 4 Ryzen cores

- **4 AMD Ryzen cores / 4 GB DDR5 RAM / 60 GB NVMe / 4 TB bandwidth**.
- Root + SSH, full control panel, 24/7.
- **No credit card** — only a student `.edu` email or student ID.
- Lifetime while student status is active (annual renewal).
- 🔗 https://freevps.edu.pl

### 🥉 Highest RAM: **Altare** — 6 GB RAM

- **6 GB RAM + 150% CPU**, up to 4 servers per team.
- **No credit card**.
- Less established — verify current terms before relying on it.
- 🔗 https://altare.gg

### Other options

- **Simafri** (2 vCPU / 4 GB / 50 GB) — no card, but requires a recognized open-source project + waitlist.
- **Oracle Cloud Always Free** (4 OCPU / 24 GB ARM) — best raw resources, but **requires a physical credit card** (prepaid/virtual rejected).
- **Render / Railway** — 512 MB / 0.5 GB RAM — below the 4 GB requirement.

## RAW setup

1. Sign up at https://rawhq.com (no card).
2. Install the CLI: `npm install -g rawhq` (or use the web dashboard).
3. Deploy a free VM:
   ```bash
   raw init
   raw deploy --type raw-free --region eu
   ```
4. SSH into the VM (the CLI prints the IP and key).
5. Run the generic VPS setup:
   ```bash
   sudo apt-get update && sudo apt-get install -y git
   sudo git clone https://github.com/Batman2650/jesus-bot.git /opt/jesus-self
   cd /opt/jesus-self
   sudo bash setup_vps.sh
   ```
6. Fill `/opt/jesus-self/.env` and restart:
   ```bash
   sudo systemctl restart jesus.service
   sudo journalctl -u jesus.service -f
   ```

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
