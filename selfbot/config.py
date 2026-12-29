"""Configuration loader for the selfbot.
Reads secrets from .env so nothing sensitive lives in the repo.
"""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass


class Config:
    _api_id_raw = (os.getenv("API_ID") or "").strip()
    API_ID = int(_api_id_raw) if _api_id_raw.isdigit() else 0
    API_HASH = os.getenv("API_HASH", "")
    SESSION_NAME = os.getenv("SESSION_NAME", "selfbot_session")
    SESSION_STRING = os.getenv("SESSION_STRING", None)

    # Command prefix, e.g. ".help"
    PREFIX = os.getenv("PREFIX", ".")

    # Feature toggles
    ENABLE_ANTI_DELETE = os.getenv("ENABLE_ANTI_DELETE", "true").lower() == "true"
    ENABLE_TIMED_SAVER = os.getenv("ENABLE_TIMED_SAVER", "true").lower() == "true"

    # Premium (custom) emoji decorations for Chat Guardian saved messages.
    # A user selfbot runs on a Premium account, so <tg-emoji> tags send fine.
    PREMIUM_EMOJI_ENABLED = os.getenv("PREMIUM_EMOJI_ENABLED", "true").lower() == "true"
    # Optional JSON map to skip the lookup, e.g. {"🛡": 5368324170671202286}
    PREMIUM_EMOJI_MAP = os.getenv("PREMIUM_EMOJI_MAP", "").strip()

    # Where saved media goes
    DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads"))

    # Optional proxy for Telegram (needed in Iran). Format:
    #   socks5://user:pass@host:port  or  http://host:port  or  MTProxy
    TG_PROXY = os.getenv("TG_PROXY", "").strip() or None
    # Telethon transport: "obfuscated" (default) survives datacenter resets better
    # than plain TcpFull. Set TG_CONNECTION=full to force the old transport.
    TG_CONNECTION = (os.getenv("TG_CONNECTION", "obfuscated") or "obfuscated").strip().lower()
    # "1"/"true" = force IPv6, "0"/"false" = force IPv4, empty = auto.
    TG_USE_IPV6 = os.getenv("TG_USE_IPV6", "").strip().lower()

    def proxy_tuple(self):
        """Return (scheme, host, port, rdns, username, password) for Telethon, or None.

        Read TG_PROXY at call time so auto_proxy.ensure_proxy_env() can set it
        after this module was imported.
        MTProto links (t.me/proxy?...) are handled separately in selfbot/client.py.
        """
        p = (os.getenv("TG_PROXY", "") or self.TG_PROXY or "").strip() or None
        if not p:
            return None
        if "t.me/proxy" in p.lower() or "tg://proxy" in p.lower():
            return None
        try:
            from urllib.parse import urlparse
            u = urlparse(p)
            if not u.hostname or not u.port:
                return None
            return (u.scheme, u.hostname, u.port, True, u.username, u.password)
        except Exception:
            return None


config = Config()
