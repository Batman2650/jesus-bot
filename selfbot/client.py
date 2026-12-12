"""Telethon client bootstrap."""
import logging

from telethon import TelegramClient
from telethon.sessions import StringSession

from .config import config

log = logging.getLogger("selfbot")


def build_client(session_string=None) -> TelegramClient:
    if not config.API_ID or not config.API_HASH:
        raise SystemExit(
            "API_ID / API_HASH missing. Fill them in .env (get them from https://my.telegram.org)."
        )
    proxy = config.proxy_tuple()
    kwargs = {
        # Robust auto-reconnect — Telethon's defaults are too weak for long-run bots.
        "connection_retries": 5,        # fewer retries; each one blocks for retry_delay
        "retry_delay": 2,
        "request_retries": 5,
        "auto_reconnect": True,
        "timeout": 30,
        "use_ipv6": False,             # IPv6 is often flaky on hosts
        "sequential_updates": False,     # parallel update handlers
    }
    if proxy:
        kwargs["proxy"] = proxy
        log.info("Using Telegram proxy: %s://%s:%s", proxy[0], proxy[1], proxy[2])
    if session_string:
        client = TelegramClient(StringSession(session_string), config.API_ID, config.API_HASH, **kwargs)
    elif config.SESSION_STRING:
        client = TelegramClient(StringSession(config.SESSION_STRING), config.API_ID, config.API_HASH, **kwargs)
    else:
        client = TelegramClient(config.SESSION_NAME, config.API_ID, config.API_HASH, **kwargs)
    return client
