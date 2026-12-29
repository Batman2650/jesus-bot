"""Auto-proxy: keep a working proxy for Telegram even behind filtering.

On Render/foreign servers api.telegram.org is reachable directly -> no proxy needed.
On filtered networks this fetches/tests local proxies and selects a working one.
"""
import asyncio
import logging
import os
import socket

import aiohttp

log = logging.getLogger("selfbot.auto_proxy")

TG_HOST = "api.telegram.org"
TG_PORT = 443

def _is_valid_proxy_url(url: str) -> bool:
    """Accept HTTP/SOCKS proxy URLs and MTProto proxy links (t.me/proxy).

    MTProxy links are handled natively by Telethon (selfbot/client.py); the
    aiogram management bot can only use HTTP/SOCKS proxies.
    """
    if not url:
        return False
    low = url.lower()
    if "t.me/proxy" in low or "tg://proxy" in low:
        return True
    return url.startswith(("http://", "https://", "socks5://", "socks4://"))


def _is_mtproxy(url: str) -> bool:
    low = (url or "").lower()
    return "t.me/proxy" in low or "tg://proxy" in low

CANDIDATE_PROXIES = [
    os.getenv("TG_PROXY", "").strip(),
    # Cloudflare WARP local SOCKS proxies (InstaBox workaround).
    # NOTE: InstaBox free plan forbids VPN/tunnel clients (Terms 2(e)); this
    # was re-enabled at the user's explicit request to keep the host working.
    "socks5://127.0.0.1:8086",   # warp-plus default
    "socks5://127.0.0.1:40000",  # cloudflare-warp proxy mode
    "http://127.0.0.1:10809",
    "http://127.0.0.1:12334",
    "http://127.0.0.1:2334",
    "http://127.0.0.1:7890",
    "http://127.0.0.1:2080",
    "socks5://127.0.0.1:10808",
    "socks5://127.0.0.1:12335",
    # Extra common local clients (v2rayN / Hiddify / Clash / Nekoray)
    "socks5://127.0.0.1:1080",
    "http://127.0.0.1:1087",
    "http://127.0.0.1:8889",
    "socks5://127.0.0.1:7891",
    "http://127.0.0.1:7897",
    "socks5://127.0.0.1:2333",
    "http://127.0.0.1:12333",
]
CANDIDATE_PROXIES = [p for p in CANDIDATE_PROXIES if p and _is_valid_proxy_url(p)]


def _tcp_reachable(host: str, port: int, timeout: float = 6.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


async def _http_proxy_works(proxy_url: str, timeout: float = 8.0) -> bool:
    """Check a proxy by fetching api.telegram.org through it.

    aiohttp only speaks HTTP proxies natively; SOCKS needs aiohttp_socks.
    """
    try:
        if proxy_url.startswith(("socks5://", "socks4://")):
            try:
                from aiohttp_socks import ProxyConnector
            except ImportError:
                log.warning("[auto_proxy] aiohttp_socks not installed; cannot test %s", proxy_url)
                return False
            connector = ProxyConnector.from_url(proxy_url)
            async with aiohttp.ClientSession(
                connector=connector,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as s:
                async with s.get(f"https://{TG_HOST}/", ssl=False) as resp:
                    return resp.status < 600
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.get(f"https://{TG_HOST}/", proxy=proxy_url, ssl=False) as resp:
                return resp.status < 600
    except Exception as e:
        log.debug("[auto_proxy] proxy %s failed: %s", proxy_url, e)
        return False


async def _direct_telegram_works(use_ipv6: bool, timeout: float = 8.0) -> bool:
    """End-to-end HTTPS check over a specific IP family.

    A plain TCP connect is not enough: some cloud IPv4 ranges connect to
    Telegram and are immediately reset (Connection reset by peer).
    """
    import socket as _socket
    family = _socket.AF_INET6 if use_ipv6 else _socket.AF_INET
    connector = aiohttp.TCPConnector(family=family, ssl=False)
    try:
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as s:
            async with s.get(f"https://{TG_HOST}/", ssl=False) as resp:
                return resp.status < 600
    except Exception as e:
        log.debug("[auto_proxy] direct %s failed: %s", "IPv6" if use_ipv6 else "IPv4", e)
        return False
    finally:
        try:
            await connector.close()
        except Exception:
            pass


async def detect_best_proxy() -> str | None:
    # 1) Local proxies first (including Cloudflare WARP on 127.0.0.1:40000/8086).
    #    InstaBox blocks direct Telegram MTProto, so WARP is the working path.
    for proxy in CANDIDATE_PROXIES:
        try:
            ok = await _http_proxy_works(proxy, timeout=3.0)
        except Exception:
            ok = False
        if ok:
            log.info(f"[auto_proxy] Working proxy found: {proxy}")
            return proxy
    # 2) MTProxy pool (Telethon native). Prefer this over direct because a host
    #    whose HTTPS reaches api.telegram.org can still have its MTProto traffic
    #    DPI-blocked (the 'Server closed the connection: 0 bytes read' loop).
    try:
        from selfbot.proxy_pool import load_proxies
        _pool = load_proxies()
        if _pool:
            log.info("[auto_proxy] MTProxy pool has %d candidates — using pooled proxy", len(_pool))
            return _pool[0]
    except Exception as _pe:
        log.debug(f"[auto_proxy] pool check failed: {_pe}")
    # 3) Direct Telegram (IPv6 then IPv4) as last resort.
    log.warning("[auto_proxy] No local proxy or MTProxy pool worked; testing direct Telegram...")
    for use_ipv6 in (True, False):
        try:
            if await _direct_telegram_works(use_ipv6, timeout=4.0):
                os.environ["TG_USE_IPV6"] = "1" if use_ipv6 else "0"
                log.info("[auto_proxy] Direct Telegram reachable over %s - no proxy needed.", "IPv6" if use_ipv6 else "IPv4")
                return None
        except Exception:
            pass
    log.error(
        "[auto_proxy] No working proxy found and direct Telegram blocked. "
        "Install/start Cloudflare WARP (instabox_install_warp.sh) or set TG_PROXY."
    )
    return None


async def ensure_proxy_env(force: bool = False) -> str | None:
    current = os.getenv("TG_PROXY", "").strip()
    if current and not _is_valid_proxy_url(current):
        log.warning("[auto_proxy] TG_PROXY is not a valid HTTP/SOCKS proxy (MTProxy is unsupported). Ignoring.")
        current = ""
        os.environ.pop("TG_PROXY", None)
    if current and _is_mtproxy(current):
        # MTProto proxy links can't be tested via aiohttp; trust them and let
        # Telethon handle the connection (selfbot/client.py parses the link).
        log.info("[auto_proxy] using MTProto proxy from TG_PROXY")
        return current
    if current and not force:
        # Verify the configured proxy actually reaches Telegram. A stale entry
        # (e.g. a local client that is no longer running) would otherwise keep
        # every Telegram call failing forever with no visible reason.
        try:
            ok = await _http_proxy_works(current)
        except Exception:
            ok = False
        if ok:
            return current
        log.warning("[auto_proxy] configured TG_PROXY %s is not working; probing alternatives", current)
        force = True
    best = await detect_best_proxy()
    if best:
        os.environ["TG_PROXY"] = best
    elif current:
        # Configured proxy is dead and no alternative was found. Drop it so the
        # bot falls back to the direct path instead of retrying a dead endpoint.
        os.environ.pop("TG_PROXY", None)
    return best


async def proxy_refresh_loop(interval_seconds: int = 600):
    _tick = 0
    while True:
        await asyncio.sleep(interval_seconds)
        _tick += 1
        try:
            # Every 3rd tick (~30 min), refresh the MTProxy list from public
            # HTTPS sources so the pool never goes stale.
            if _tick % 3 == 0:
                try:
                    from selfbot.proxy_pool import fetch_from_urls
                    await fetch_from_urls()
                except Exception as _fe:
                    log.debug(f"[auto_proxy] pool refresh failed: {_fe}")
            # Re-evaluate on every tick: a previously working local proxy may
            # have gone away, and a new one may have appeared.
            await ensure_proxy_env(force=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error(f"[auto_proxy] refresh error: {e}")
