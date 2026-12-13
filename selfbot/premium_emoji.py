"""Premium (custom) emoji helpers for the selfbot.

Why this works: the selfbot runs on a *user* account that has Telegram Premium,
so Telegram accepts `<tg-emoji emoji-id="...">X</tg-emoji>` in Saved Messages
("me") with no error and no Bot-API username/Fragment requirement.

IDs are never hardcoded: each emoticon is resolved once through
`messages.SearchCustomEmoji` and cached in memory. If a lookup fails for any
reason, the plain emoji is used instead, so nothing ever breaks.
"""
import json
import logging
import time

from selfbot.config import config

log = logging.getLogger("selfbot.premium_emoji")


def _check_telethon_support() -> None:
    """Warn loudly if the installed Telethon predates <tg-emoji> HTML support (v1.41)."""
    try:
        import telethon
        from telethon.extensions import html as _html
        import inspect as _inspect

        if "tg-emoji" not in _inspect.getsource(_html):
            log.error(
                "Telethon %s has NO <tg-emoji> support: premium emoji will be sent "
                "as plain emoji. Upgrade to telethon>=1.41.",
                telethon.__version__,
            )
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not verify Telethon tg-emoji support: %s", exc)


_check_telethon_support()

# emoji -> custom emoji document_id
_CACHE: dict = {}
# emoji -> monotonic timestamp of last failed lookup (retried after _RETRY_AFTER)
_NEG: dict = {}
_RETRY_AFTER = 600.0  # seconds

_MAP = None
_RUNTIME = {"enabled": None}


def is_enabled() -> bool:
    if _RUNTIME["enabled"] is not None:
        return bool(_RUNTIME["enabled"])
    return bool(getattr(config, "PREMIUM_EMOJI_ENABLED", True))


def set_enabled(value: bool) -> None:
    """Session-only override (does not touch .env)."""
    _RUNTIME["enabled"] = bool(value)


def _env_map() -> dict:
    global _MAP
    if _MAP is None:
        _MAP = {}
        raw = getattr(config, "PREMIUM_EMOJI_MAP", "") or ""
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    for key, val in data.items():
                        try:
                            _MAP[str(key)] = int(val)
                        except (TypeError, ValueError):
                            continue
            except Exception as exc:  # noqa: BLE001
                log.warning("PREMIUM_EMOJI_MAP is not valid JSON: %s", exc)
    return _MAP


async def resolve_id(client, emoji: str):
    """Return the custom emoji document_id for `emoji`, or None."""
    if not emoji or not is_enabled():
        return None

    mapped = _env_map().get(emoji)
    if mapped:
        return mapped

    cached = _CACHE.get(emoji)
    if cached:
        return cached

    last_fail = _NEG.get(emoji)
    if last_fail is not None and (time.monotonic() - last_fail) < _RETRY_AFTER:
        return None

    try:
        from telethon.tl.functions.messages import SearchCustomEmojiRequest

        result = await client(SearchCustomEmojiRequest(emoticon=emoji, hash=0))
        ids = getattr(result, "document_id", None) or []
        if ids:
            doc_id = int(ids[0])
            _CACHE[emoji] = doc_id
            _NEG.pop(emoji, None)
            log.info("Resolved premium emoji %r -> %s", emoji, doc_id)
            return doc_id
    except Exception as exc:  # noqa: BLE001
        log.debug("premium emoji lookup failed for %r: %s", emoji, exc)

    _NEG[emoji] = time.monotonic()
    return None


async def decorate(client, emoji: str) -> str:
    """HTML fragment: premium emoji when resolvable, plain emoji otherwise."""
    doc_id = await resolve_id(client, emoji)
    if not doc_id:
        return emoji
    return f'<tg-emoji emoji-id="{doc_id}">{emoji}</tg-emoji>'
