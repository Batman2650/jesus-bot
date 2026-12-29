"""Fetch fresh MTProto proxy links from trusted Telegram channels.

Usage (on the host, with the selfbot venv):
    python fetch_proxies.py
    python fetch_proxies.py --channels iRoProxy iProxyem --limit 300

It uses your existing selfbot session (SESSION_STRING or SESSION_NAME from
.env) to read the last N messages of each channel, extracts every
`t.me/proxy?server=...&port=...&secret=...` link, and merges them into
`proxies.txt` (deduped). The bot's proxy pool (selfbot/proxy_pool.py) reads
this file automatically on startup and rotates on failures.

Run this periodically (e.g. cron every 6h) to keep the pool fresh:
    0 */6 * * * cd /opt/jesus-self && /opt/jesus-self/venv/bin/python fetch_proxies.py >> /var/log/fetch_proxies.log 2>&1
"""
import argparse
import asyncio
import logging
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
log = logging.getLogger("fetch_proxies")


async def _run(channels: list[str], limit: int) -> int:
    from selfbot.client import build_client, authorize_client
    from selfbot.proxy_pool import refresh_from_channels

    log.info("Building Telethon client from existing session...")
    client = build_client()
    try:
        me = await authorize_client(client)
        log.info("Logged in as %s (id=%s)", getattr(me, "username", "?"), getattr(me, "id", "?"))
    except Exception as e:
        log.error("Login failed: %s: %s", type(e).__name__, e)
        try:
            await client.disconnect()
        except Exception:
            pass
        return 0

    try:
        n = await refresh_from_channels(client, channels=channels, limit=limit)
        log.info("Done. %d proxies found and saved to proxies.txt", n)
        return n
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch MTProto proxies from Telegram channels")
    ap.add_argument("--channels", nargs="*", default=None,
                    help="Channel usernames (default: iRoProxy iProxyem)")
    ap.add_argument("--limit", type=int, default=200,
                    help="Max messages per channel (default: 200)")
    args = ap.parse_args()
    channels = args.channels or ["iRoProxy", "iProxyem"]
    try:
        n = asyncio.run(_run(channels, args.limit))
    except KeyboardInterrupt:
        log.info("Interrupted")
        return 130
    return 0 if n > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
