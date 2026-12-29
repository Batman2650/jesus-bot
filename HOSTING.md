# Free Hosting Options for Jesus Self

> Last researched: 2026-12-29. Always verify current terms on the provider's site.

## Criteria

1. **Free and permanent** (no expiry).
2. **No credit card** required.
3. **High resources** — enough RAM for management bot + selfbot + Telethon (observed peak ~580 MB on InstaBox).
4. Sleep is acceptable (uptime ping can keep it awake), but high RAM/CPU is the priority.

## Comparison (no-card hosts, high resources)

> **2026 update:** Hugging Face Docker Spaces are paid. Render's 512 MB RAM is too low for this bot.

| Host | Card? | RAM / CPU | Disk | Type | Sleep | Verdict |
|------|-------|-----------|------|------|-------|---------|
| **RAW (rawhq)** | **No** | **2 vCPU / 4 GB** | **40 GB SSD** | **Real Linux VM (root + SSH + public IPv4)** | none (24/7) | **Best no-card high-resource option** |
| **Simafri** | No (application) | 2 vCPU / 4 GB | 50 GB | Managed VPS | none | Requires an open-source project + waitlist |
| **Uppcoder** | No | 2 GB RAM | 2 GB disk | App hosting + DB | none (always-on) | Good, but disk only 2 GB |
| **FreeVPS.edu.pl** | No | 4-Core / 4 GB | 40 GB | Community VPS | none | Best effort, not guaranteed permanent |
| **Oracle Cloud Always Free** | **Yes** (physical) | 2 OCPU / 12 GB ARM | 200 GB | Real VM | idle reclaim | Best resources, but **needs a card** |
| Render (Free) | No | 512 MB / 0.1 CPU | ephemeral | Container | 15 min | ❌ RAM too low |
| SnapDeploy | No | 512 MB | ephemeral | Container | 15 min | ❌ 100 h/month cap |

## Recommendation

**RAW (rawhq)** — https://rawhq.com — is the best no-card, high-resource option:

- **Free forever tier: 2 vCPU / 4 GB RAM / 40 GB SSD** — 8× the RAM of Render.
- **Real Linux VM** (Ubuntu 24.04) with **root access**, **public IPv4 + IPv6**, and **SSH** — not a container, not a sandbox.
- **No credit card required**, no trial period.
- Regions: EU (Nuremberg), EU (Helsinki), US East (Ashburn), US West (Hillsboro), Singapore.
- No egress fees, no bandwidth metering.
- Deploy in ~30 seconds: `npm install -g rawhq && raw init && raw deploy --type raw-free --region eu`.
- Works directly with `setup_vps.sh` (real VM, systemd, root).

**Caveat:** RAW is a newer provider (2026). Treat it as best-effort for now; keep a backup of `SESSION_STRING` and `.env` outside the host.

### Alternatives

- **Uppcoder** (2 GB RAM, 2 GB disk, always-on, no card) — https://portal.uppcoder.com
- **Simafri** (2 vCPU / 4 GB / 50 GB, no card, application-based) — requires a recognized open-source project.
- **Oracle Cloud Always Free** — best resources (2 OCPU / 12 GB ARM, 200 GB) but **requires a physical credit card**.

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
