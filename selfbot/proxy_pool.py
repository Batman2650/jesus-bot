"""MTProto proxy pool — keeps a rotating list of working proxies.

Sources (in priority order):
  1. TG_PROXY env (if it's an MTProxy link)
  2. TG_MPROXY_LIST env (comma-separated t.me/proxy links)
  3. proxies.txt file (one link per line) — auto-filled from Telegram channels

Channels the user trusts (auto-refreshed when a Telegram client is available):
  - @iRoProxy
  - @iProxyem
"""
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("selfbot.proxy_pool")

PROXY_FILE = Path(os.getenv("PROXY_FILE", "proxies.txt"))
TRUSTED_CHANNELS = ["iRoProxy", "iProxyem"]

# t.me/proxy?server=...&port=...&secret=...  (also tg://proxy?... and https://t.me/proxy?...)
_MT_PROXY_RE = re.compile(
    r"(?:(?:https?://)?(?:t\.me|telegram\.me)/proxy|tg://proxy)\?[^\s\"'<>]+",
    re.IGNORECASE,
)


# ── In-memory rotation state ────────────────────────────────────────────
_POOL: list[str] = []
_INDEX: int = 0
_BAD: set[str] = set()


def _normalize(link: str) -> str:
    """Normalize an MTProxy link: strip whitespace and ensure t.me prefix."""
    s = (link or "").strip().strip('"').strip("'")
    if not s:
        return ""
    if s.startswith("tg://proxy?"):
        s = "t.me/proxy?" + s.split("?", 1)[1]
    if s.startswith("http://") or s.startswith("https://"):
        s = s.split("://", 1)[1]
    if s.startswith("telegram.me/proxy?"):
        s = "t.me/proxy?" + s.split("?", 1)[1]
    if not s.startswith("t.me/proxy?"):
        return ""
    return s


def _is_mtproxy(link: str) -> bool:
    low = (link or "").lower()
    return "t.me/proxy?" in low or "tg://proxy?" in low


def _read_proxy_file() -> list[str]:
    """Read proxies.txt (one link per line, '#' comments allowed)."""
    out: list[str] = []
    try:
        if PROXY_FILE.is_file():
            for line in PROXY_FILE.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                n = _normalize(line)
                if n:
                    out.append(n)
    except Exception as e:
        log.debug(f"[proxy_pool] read {PROXY_FILE} failed: {e}")
    return out


def _read_env_list() -> list[str]:
    raw = (os.getenv("TG_MPROXY_LIST") or "").strip()
    if not raw:
        return []
    out: list[str] = []
    for part in raw.split(","):
        n = _normalize(part)
        if n:
            out.append(n)
    return out


def load_proxies() -> list[str]:
    """Return the deduped list of all configured proxy links."""
    global _POOL
    cands: list[str] = []
    # 1) TG_PROXY if it's an MTProxy
    tp = (os.getenv("TG_PROXY") or "").strip()
    if _is_mtproxy(tp):
        n = _normalize(tp)
        if n:
            cands.append(n)
    # 2) TG_MPROXY_LIST env
    cands.extend(_read_env_list())
    # 3) proxies.txt file
    cands.extend(_read_proxy_file())
    # Dedupe preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for c in cands:
        if c and c not in seen:
            seen.add(c)
            uniq.append(c)
    _POOL = uniq
    return uniq


def _tcp_ok(proxy_link: str, timeout: float = 2.5) -> bool:
    """Quick TCP reachability check for an MTProxy link's server:port."""
    import socket as _sock
    from urllib.parse import urlparse as _up, parse_qs as _pq
    try:
        qs = _pq(_up(proxy_link).query)
        host = (qs.get("server") or [""])[0].strip()
        port_s = (qs.get("port") or [""])[0].strip()
        if not host or not port_s:
            return False
        port = int(port_s)
        with _sock.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def get_next_proxy() -> str | None:
    """Return the next REACHABLE proxy in round-robin order, or None."""
    global _INDEX
    if not _POOL:
        load_proxies()
    if not _POOL:
        return None
    _tries = len(_POOL)
    for _ in range(_tries):
        p = _POOL[_INDEX % len(_POOL)]
        _INDEX = (_INDEX + 1) % len(_POOL)
        if p in _BAD:
            continue
        if _tcp_ok(p):
            return p
        # Dead at TCP level — mark bad so we skip it
        _BAD.add(p)
    # All marked bad — reset and try again without TCP check
    _BAD.clear()
    if _POOL:
        p = _POOL[_INDEX % len(_POOL)]
        _INDEX = (_INDEX + 1) % len(_POOL)
        return p
    return None


def mark_bad(proxy: str) -> None:
    """Mark a proxy as bad for the current process (will be skipped on rotation)."""
    n = _normalize(proxy)
    if n:
        _BAD.add(n)
        log.warning(f"[proxy_pool] marked bad: {n[:60]}...")


def save_proxies(proxies: list[str]) -> None:
    """Write the deduped proxy list to proxies.txt."""
    seen: set[str] = set()
    lines: list[str] = []
    for p in proxies:
        n = _normalize(p)
        if n and n not in seen:
            seen.add(n)
            lines.append(n)
    try:
        PROXY_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log.info(f"[proxy_pool] saved {len(lines)} proxies to {PROXY_FILE}")
    except Exception as e:
        log.warning(f"[proxy_pool] save failed: {e}")


def extract_proxies_from_text(text: str) -> list[str]:
    """Extract all t.me/proxy links from arbitrary text."""
    out: list[str] = []
    try:
        for m in _MT_PROXY_RE.findall(text or ""):
            n = _normalize(m)
            if n:
                out.append(n)
    except Exception:
        pass
    return out


# Public raw proxy lists (HTTPS — not blocked even when Telegram MTProto is).
# These are aggregated + verified lists refreshed hourly.
PUBLIC_SOURCES = [
    "https://tgmtproxy.github.io/mtproxy/proxies.txt",
]


async def fetch_from_urls(urls: list[str] | None = None, timeout: int = 15) -> int:
    """Download MTProxy links from public raw text lists and merge into proxies.txt.

    Returns the number of NEW proxies added.
    """
    import aiohttp
    srcs = urls or PUBLIC_SOURCES
    found: list[str] = []
    for url in srcs:
        try:
            # ssl=False: on minimal hosts the system CA bundle is missing/outdated
            # and certifi may not be installed. These are public read-only lists.
            _conn = aiohttp.TCPConnector(ssl=False)
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout), connector=_conn
            ) as s:
                async with s.get(url) as resp:
                    if resp.status != 200:
                        log.warning(f"[proxy_pool] {url} -> HTTP {resp.status}")
                        continue
                    txt = await resp.text(errors="ignore")
            n_before = len(found)
            for line in txt.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                for p in extract_proxies_from_text(line):
                    found.append(p)
            log.info(f"[proxy_pool] {url} -> {len(found) - n_before} proxies")
        except Exception as e:
            log.warning(f"[proxy_pool] fetch {url} failed: {type(e).__name__}: {e}")
    if not found:
        return 0
    existing = _read_proxy_file()
    seen: set[str] = set()
    uniq: list[str] = []
    for p in found + existing:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    save_proxies(uniq)
    load_proxies()
    log.info(f"[proxy_pool] public fetch → {len(uniq)} total proxies in pool")
    return len(found)


async def refresh_from_channels(client, channels: list[str] | None = None, limit: int = 200) -> int:
    """Read recent messages from trusted Telegram channels and collect MTProxy links.

    Returns the number of new proxies saved. Safe to call with any connected
    Telethon client (the user's own session works).
    """
    chans = channels or TRUSTED_CHANNELS
    found: list[str] = []
    for ch in chans:
        try:
            entity = await client.get_entity(ch)
        except Exception as e:
            log.warning(f"[proxy_pool] cannot resolve @{ch}: {type(e).__name__}: {e}")
            continue
        try:
            async for msg in client.iter_messages(entity, limit=limit):
                try:
                    txt = msg.message or ""
                    # Also inspect entities for text_url / url (buttons)
                    if not txt and getattr(msg, "reply_markup", None):
                        try:
                            for row in msg.reply_markup.rows:
                                for btn in row.buttons:
                                    u = getattr(btn, "url", None)
                                    if u and _is_mtproxy(u):
                                        found.append(_normalize(u))
                        except Exception:
                            pass
                    for p in extract_proxies_from_text(txt):
                        found.append(p)
                    # Also check message entities for url
                    for ent in (getattr(msg, "entities", None) or []):
                        u = getattr(ent, "url", None)
                        if u and _is_mtproxy(u):
                            found.append(_normalize(u))
                except Exception:
                    continue
        except Exception as e:
            log.warning(f"[proxy_pool] iter_messages @{ch} failed: {type(e).__name__}: {e}")
            continue
    # Merge with existing file and save
    existing = _read_proxy_file()
    allp = found + existing
    seen: set[str] = set()
    uniq: list[str] = []
    for p in allp:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    save_proxies(uniq)
    # Reload pool
    load_proxies()
    log.info(f"[proxy_pool] refresh from {len(chans)} channels → {len(uniq)} total proxies")
    return len(found)
