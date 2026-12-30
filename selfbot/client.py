"""Telethon client bootstrap."""
import logging
import os
import socket

from telethon import TelegramClient
from telethon.sessions import StringSession

try:
    from telethon.network import ConnectionTcpObfuscated
except Exception:  # pragma: no cover
    ConnectionTcpObfuscated = None
try:
    from telethon.network import ConnectionTcpFull
except Exception:  # pragma: no cover
    ConnectionTcpFull = None

try:
    from telethon.network import ConnectionTcpMTProxyRandomizedIntermediate
except Exception:  # pragma: no cover
    ConnectionTcpMTProxyRandomizedIntermediate = None


def _parse_mtproxy(url: str):
    """Parse an MTProto proxy link into (host, port, secret) or return None.

    Supported formats:
      t.me/proxy?server=HOST&port=PORT&secret=HEX
      tg://proxy?server=HOST&port=PORT&secret=HEX
    """
    if not url:
        return None
    low = url.lower()
    if "t.me/proxy" not in low and "tg://proxy" not in low:
        return None
    try:
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(url).query)
        server = (qs.get("server") or [""])[0].strip()
        port_s = (qs.get("port") or [""])[0].strip()
        secret = (qs.get("secret") or [""])[0].strip()
        if not server or not port_s or not secret:
            return None
        port = int(port_s)
        return (server, port, secret)
    except Exception:
        return None

from .config import config

log = logging.getLogger("selfbot")


def _env_bool(name: str, default=None):
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _ipv6_reachable() -> bool:
    """Best-effort IPv6 probe for Telegram. Used only when TG_USE_IPV6 is unset."""
    try:
        infos = socket.getaddrinfo("api.telegram.org", 443, socket.AF_INET6, socket.SOCK_STREAM)
        if not infos:
            return False
        host, port = infos[0][4][0], infos[0][4][1]
        with socket.create_connection((host, port), timeout=4):
            return True
    except OSError:
        return False


def _connection_class():
    name = (os.getenv("TG_CONNECTION", "obfuscated") or "obfuscated").strip().lower()
    if name in ("full", "tcpfull", "tcp_full") and ConnectionTcpFull is not None:
        return ConnectionTcpFull
    if ConnectionTcpObfuscated is not None:
        return ConnectionTcpObfuscated
    return None


class SessionNotAuthorized(RuntimeError):
    """Raised when a stored session string is no longer authorized."""


async def authorize_client(client: TelegramClient):
    """Connect and verify the session WITHOUT any interactive prompt.

    Telethon's ``client.start()`` asks for a phone number on stdin when the
    session is missing/revoked. Under systemd there is no stdin, so it raises
    EOFError (and prints 'Please enter your phone'). We never want an automated
    host to attempt an interactive login: only an already-authorized session is
    acceptable here.
    """
    from telethon.errors import (
        AuthKeyDuplicatedError,
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UnauthorizedError,
    )

    await client.connect()
    try:
        me = await client.get_me()
    except (AuthKeyDuplicatedError, AuthKeyUnregisteredError, SessionRevokedError) as exc:
        try:
            await client.disconnect()
        except Exception:
            pass
        raise SessionNotAuthorized(f"session revoked: {type(exc).__name__}") from exc
    except UnauthorizedError as exc:
        try:
            await client.disconnect()
        except Exception:
            pass
        raise SessionNotAuthorized("session not authorized") from exc
    if me is None:
        try:
            await client.disconnect()
        except Exception:
            pass
        raise SessionNotAuthorized("session returned no user")
    return me


def build_client(session_string=None, forced_proxy_link=None) -> TelegramClient:
    if not config.API_ID or not config.API_HASH:
        raise SystemExit(
            "API_ID / API_HASH missing. Fill them in .env (get them from https://my.telegram.org)."
        )
    proxy = config.proxy_tuple()
    # MTProto proxy support (Telethon native). TG_PROXY may hold a t.me/proxy link.
    # If TG_PROXY is not an MTProxy, fall back to the rotating proxy pool
    # (sources: TG_MPROXY_LIST env + proxies.txt file, auto-filled from
    # @iRoProxy / @iProxyem via selfbot/proxy_pool.py).
    if forced_proxy_link:
        mtproxy = _parse_mtproxy(forced_proxy_link)
        if mtproxy is not None:
            log.info("[proxy_pool] using forced MTProxy: %s:%s", mtproxy[0], mtproxy[1])
    else:
        _tp_raw = (os.getenv("TG_PROXY", "") or "").strip()
        mtproxy = _parse_mtproxy(_tp_raw)
    if mtproxy is None and not proxy and not forced_proxy_link:
        try:
            from selfbot.proxy_pool import get_next_proxy
            _pool_link = get_next_proxy()
            if _pool_link:
                mtproxy = _parse_mtproxy(_pool_link)
                if mtproxy is not None:
                    log.info("[proxy_pool] using pooled MTProxy: %s:%s", mtproxy[0], mtproxy[1])
        except Exception as _pe:
            log.debug("[proxy_pool] fallback failed: %s", _pe)
    use_ipv6 = _env_bool("TG_USE_IPV6")
    if use_ipv6 is None:
        # Auto: prefer IPv6 when it actually resolves/connects; otherwise IPv4.
        use_ipv6 = _ipv6_reachable()
    kwargs = {
        # Robust auto-reconnect — Telethon's defaults are too weak for long-run bots.
        "connection_retries": 10,
        "retry_delay": 3,
        "request_retries": 5,
        "auto_reconnect": True,
        "timeout": 30,
        "use_ipv6": use_ipv6,
        "sequential_updates": False,
    }
    conn_cls = _connection_class()
    if mtproxy and ConnectionTcpMTProxyRandomizedIntermediate is not None:
        # MTProto proxy: Telethon needs the MTProxy connection class + (host, port, secret).
        conn_cls = ConnectionTcpMTProxyRandomizedIntermediate
        kwargs["proxy"] = mtproxy
        log.info("Using MTProto proxy: %s:%s", mtproxy[0], mtproxy[1])
    elif proxy:
        kwargs["proxy"] = proxy
        log.info("Using Telegram proxy: %s://%s:%s", proxy[0], proxy[1], proxy[2])
    if conn_cls is not None:
        kwargs["connection"] = conn_cls
    log.info("Telegram transport: %s | use_ipv6=%s", conn_cls.__name__ if conn_cls else "default", use_ipv6)
    if session_string is not None:
        client = TelegramClient(StringSession(session_string), config.API_ID, config.API_HASH, **kwargs)
    elif config.SESSION_STRING:
        client = TelegramClient(StringSession(config.SESSION_STRING), config.API_ID, config.API_HASH, **kwargs)
    else:
        client = TelegramClient(config.SESSION_NAME, config.API_ID, config.API_HASH, **kwargs)
    return client
