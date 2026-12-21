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
    """Reject MTProxy links (t.me/proxy?...) and other non-HTTP/SOCKS URLs."""
    if not url:
        return False
    if "t.me/proxy" in url or "tg://proxy" in url:
        return False
    return url.startswith(("http://", "https://", "socks5://", "socks4://"))

CANDIDATE_PROXIES = [
    os.getenv("TG_PROXY", "").strip(),
    "http://127.0.0.1:10809",
    "http://127.0.0.1:12334",
    "http://127.0.0.1:2334",
    "http://127.0.0.1:7890",
    "http://127.0.0.1:2080",
    "socks5://127.0.0.1:10808",
    "socks5://127.0.0.1:12335",
]
CANDIDATE_PROXIES = [p for p in CANDIDATE_PROXIES if p and _is_valid_proxy_url(p)]


def _tcp_reachable(host: str, port: int, timeout: float = 6.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


async def _http_proxy_works(proxy_url: str, timeout: float = 8.0) -> bool:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.get(f"https://{TG_HOST}/", proxy=proxy_url, ssl=False) as resp:
                return resp.status < 600
    except Exception:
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
    # Prefer IPv6: many cloud IPv4 ranges are reset by Telegram.
    for use_ipv6 in (True, False):
        if await _direct_telegram_works(use_ipv6):
            os.environ["TG_USE_IPV6"] = "1" if use_ipv6 else "0"
            os.environ.pop("TG_PROXY", None)
            log.info("[auto_proxy] Direct Telegram reachable over %s - no proxy needed.", "IPv6" if use_ipv6 else "IPv4")
            return None
    log.warning("[auto_proxy] Direct Telegram blocked/reset on both IPv4 and IPv6. Probing local proxies...")
    for proxy in CANDIDATE_PROXIES:
        try:
            ok = await _http_proxy_works(proxy)
        except Exception:
            ok = False
        if ok:
            log.info(f"[auto_proxy] Working proxy found: {proxy}")
            return proxy
    log.error(
        "[auto_proxy] No working proxy found and direct Telegram blocked. "
        "Start a local VPN/proxy or set TG_PROXY in env."
    )
    return None


async def ensure_proxy_env(force: bool = False) -> str | None:
    current = os.getenv("TG_PROXY", "").strip()
    if current and not _is_valid_proxy_url(current):
        log.warning("[auto_proxy] TG_PROXY is not a valid HTTP/SOCKS proxy (MTProxy is unsupported). Ignoring.")
        current = ""
        os.environ.pop("TG_PROXY", None)
    if current and not force:
        return current or None
    best = await detect_best_proxy()
    if best:
        os.environ["TG_PROXY"] = best
    return best


async def proxy_refresh_loop(interval_seconds: int = 600):
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            # If direct works again, drop stale proxy and remember the IP family.
            for use_ipv6 in (True, False):
                if await _direct_telegram_works(use_ipv6):
                    os.environ["TG_USE_IPV6"] = "1" if use_ipv6 else "0"
                    if os.getenv("TG_PROXY"):
                        log.info("[auto_proxy] Direct Telegram works again; clearing TG_PROXY")
                        os.environ.pop("TG_PROXY", None)
                    break
            else:
                log.warning("[auto_proxy] Direct Telegram unreachable - re-detecting proxy.")
                await detect_best_proxy()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error(f"[auto_proxy] refresh error: {e}")
