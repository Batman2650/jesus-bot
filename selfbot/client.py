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


def build_client(session_string=None) -> TelegramClient:
    if not config.API_ID or not config.API_HASH:
        raise SystemExit(
            "API_ID / API_HASH missing. Fill them in .env (get them from https://my.telegram.org)."
        )
    proxy = config.proxy_tuple()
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
    if conn_cls is not None:
        kwargs["connection"] = conn_cls
    if proxy:
        kwargs["proxy"] = proxy
        log.info("Using Telegram proxy: %s://%s:%s", proxy[0], proxy[1], proxy[2])
    log.info("Telegram transport: %s | use_ipv6=%s", conn_cls.__name__ if conn_cls else "default", use_ipv6)
    if session_string:
        client = TelegramClient(StringSession(session_string), config.API_ID, config.API_HASH, **kwargs)
    elif config.SESSION_STRING:
        client = TelegramClient(StringSession(config.SESSION_STRING), config.API_ID, config.API_HASH, **kwargs)
    else:
        client = TelegramClient(config.SESSION_NAME, config.API_ID, config.API_HASH, **kwargs)
    return client
