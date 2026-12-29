# Free Hosting Options for Jesus Self

> Last researched: 2026-12-29. Always verify current terms on the provider's site.

## What the bot needs

- **Persistent disk** — session files, `proxies.txt`, logs must survive restarts.
- **Always-on** (or at least no filesystem wipe on sleep).
- **Outbound HTTPS** to `api.telegram.org` and proxy lists.
- **Decent RAM** — management bot + selfbot + Telethon comfortably use 300–600 MB; 512 MB is tight.

## Comparison

| Host | Card? | RAM / CPU | Disk | Sleep / Reclaim | Persistent disk? | Verdict |
|------|-------|-----------|------|-----------------|------------------|---------|
| **Oracle Cloud Always Free** | **Yes** (physical) | 4 OCPU / 24 GB ARM + 2× AMD micro (1 GB) | 200 GB | Idle reclaim if 7-day avg CPU & RAM < 20% | ✅ Yes | **Best resources, permanent — but needs a card** |
| **Google Cloud Always Free** | Yes (verification) | 0.25 vCPU / 1 GB | 30 GB | None (permanent) | ✅ Yes | Permanent but weak; 1 GB egress/month limit |
| **FreeVPS.edu.pl** | No | 4-Core / 4 GB | 40 GB | 24/7 | ✅ Yes | Best no-card resources; community offer, not guaranteed forever |
| **Serv00.com** | No | 512 MB | 3–5 GB | 24/7 | ✅ Yes | No-card, but weak RAM |
| **Alwaysdata.com** | No | 256 MB | 1 GB | 24/7 | ✅ Yes | Too weak for this bot |
| **Render (Free)** | No | 512 MB / 0.1 CPU | ephemeral | Sleeps 15 min; **filesystem lost on spin-down** | ❌ No | Bad — loses session files |
| **Hugging Face Spaces** | No | 2 vCPU / 16 GB | **ephemeral** | Sleeps 48 h; **disk wiped on rebuild** | ❌ No | Bad — loses session files |

## Honest conclusion

There is **no** free host that is simultaneously:
1. permanent,
2. no credit card, and
3. 4 vCPU / 8 GB+.

- If **permanence + resources** matter most → **Oracle Cloud Always Free** (needs a card; set billing alerts; run a tiny CPU keepalive to avoid idle reclaim).
- If **no card** is absolute → **FreeVPS.edu.pl** (4C/4GB) is the best bet, but treat it as best-effort, not guaranteed forever.
- **Render / HF Spaces are NOT suitable** — they wipe the filesystem on sleep/rebuild, which destroys `SESSION_STRING` / `proxies.txt`.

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
