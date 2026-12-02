# Deploy Guide — Migration After Render Suspension

## 1) Why we were suspended

- Selfbot via Telethon violates Telegram ToS (see README.md). Render bans services that violate another platform's ToS.
- Spam / cheat / auto-curse features in bot/main.py fall under Render's Acceptable Use policy.
- yt-dlp + YouTube downloads + gTTS = high bandwidth. Render cut free bandwidth from 100GB to 5GB in April 2026 and suspends heavy users.
- Multiple selfbot sessions (jesus, persian, bnm) on the same workspace = ban evasion.

## 2) Safe strategy

Golden rule: code to host, sessions and data to Neon.

- DATABASE_URL stays on Neon.
- No .session, SESSION_STRING, or ENCRYPTION_KEY_SEED committed to git or baked into Docker image.
- ENCRYPTION_KEY must be identical to the one used on Render, otherwise stored sessions cannot be decrypted and users must re-login.

Split by role:

- Host 1: ROLE=manage (mgmt bot + admin selfbot + billing + osint)
- Host 2 (free): ROLE=selfonly, SHARD=1, SHARD_TOTAL=2 (user selfbots only)

## 3) Keep-alive with UptimeRobot

start_all.py runs an aiohttp server on $PORT with / returning "Jesus Self Bot is alive!".

1. In UptimeRobot create an HTTP(s) monitor on https://<your-domain>/ every 5 min.
2. This prevents sleep.

Note: this only prevents sleep; hourly quota still applies. For true 24/7 you need a VPS.

## 4) Best card-free alternatives

| Rank | Host | Free | Card | Sleep | Fit |
|------|------|------|------|-------|-----|
| 1 | SnapDeploy | 4 containers, 100h/mo | No | 15 min | Best card-free |
| 2 | Railway Free | $1 credit/mo | No | Optional | Backup 2 |
| 3 | Zeabur Free | auto-sleep | No | auto | Backup 3 |
| 4 | Back4App | 1x 256MB | No | 60 min | Mgmt-only |
| 5 | Oracle Always Free | 2 OCPU/12GB | Yes | None | Best 24/7 |
| 6 | Hetzner CX22 | 4 EUR/mo | Yes | None | Long-term paid |

## 5) SnapDeploy (do this now)

1. Open https://snapdeploy.dev and click Get Started Free.
2. Deploy from GitHub and select this repo.
3. Dockerfile is auto-detected.
4. Set env vars (same as Render, including the SAME ENCRYPTION_KEY).
   ROLE=manage
   PORT=8080
   PYTHONUNBUFFERED=1
   DATABASE_URL=postgresql://...neon...?sslmode=require
   plus API_ID, API_HASH, SESSION_NAME, BOT_TOKEN, ADMIN_ID, SESSION_STRING, GEMINI_API_KEY, GROQ_API_KEY
5. Deploy, note the https://<app>.snapdeploy.dev/ URL.
6. Add UptimeRobot monitor at 5 min interval.

## 6) Railway Free (backup 2)

1. https://railway.app -> New Project -> Deploy from GitHub repo.
2. Dockerfile auto-detected.
3. Set env vars with ROLE=selfonly, SHARD=1, SHARD_TOTAL=2, DB_POOL_MAX=2.
4. Deploy, add public domain, hook UptimeRobot.

## 7) About moving bannable logic to Neon

Not enough. Storage location does not matter; runtime behaviour does. yt-dlp, auto-curse, auto-meow, spam, etc., trigger platform or Telegram bans regardless of where the trigger logic lives. Correct approach:

1. Disable risky plugins (meow, fishing, save_cat, spam, curse, yt-dlp) when ROLE=manage. Ask me to patch start_all.py.
2. Keep Neon as the datastore only.
3. Run selfbot on a home VPS or Oracle so no host ToS applies; only Telegram ToS.

## 8) Next steps I can take

- Patch start_all.py to disable risky plugins for ROLE=manage.
- Create docker-compose.yml for local run.
- Write migrate_secrets.sh for moving env vars.
