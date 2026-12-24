"""Telegram Premium (custom) emoji helpers.

Telegram does NOT allow custom emojis in inline mode — the panel is now sent
as a DIRECT message by the Premium-owned bot (`bot/panel_sender.py`).

This module offers:
  * `tg(key)`  -> `<tg-emoji>` tag for a named emoji
  * `icon(key)`-> custom_emoji_id for inline button icons
  * `upgrade_html(text)` -> replaces every plain emoji char in an HTML
     string with its <tg-emoji> equivalent (covers ALL help texts, button
     labels and descriptions in one pass)
"""
import os
import re
from typing import Optional

# key -> (fallback emoji, custom_emoji_id)
_MAP = {
    "sparkles": ("✨", "5877318502947229960"),
    "star": ("⭐️", "5874948844935974490"),
    "settings": ("⚙️", "5258420634785947640"),
    "refresh": ("🔄", "5260687119092817530"),
    "delete": ("🗑", "5258130763148172425"),
    "diamond": ("💎", "5807465992363710697"),
    "lightning": ("⚡️", "5843553939672274145"),
    "book": ("📖", "5258328383183396223"),
    "search": ("🔍", "5260341314095947411"),
    "question": ("❓", "5258503720928288433"),
    "warning": ("⚠️", "5258474669769497337"),
    "edit": ("✏️", "5839380464116175529"),
    "lock": ("🔒", "5258476306152038031"),
    "unlock": ("🔓", "5258514780469075716"),
    "user": ("👤", "5258362837411045098"),
    "users": ("👥", "5258513401784573443"),
    "card": ("💳", "5258260149037965799"),
    "coin": ("🪙", "5258368777350816286"),
    "robot": ("🤖", "5258093637450866522"),
    "calendar": ("📅", "5258105663359294787"),
    "clock": ("⏰", "5985616167740379273"),
    "fire": ("🔥", "5420315771991497307"),
    "rocket": ("🚀", "5316571734604790521"),
    "gift": ("🎁", "5773677501825945508"),
    "location": ("📍", "6030399199030284183"),
    "chat": ("💬", "6030784887093464891"),
    "bell": ("🔔", "6039486778597970865"),
    "shield": ("🛡", "6030537007350944596"),
    "premium": ("💠", "5776023601941582822"),
    "snowflake": ("❄️", "5316599316884766402"),
    "skull": ("☠️", "5316560584869690299"),
    "stop": ("⏹", "5319109106793986870"),
    "play": ("▶️", "5316567469702264826"),
    "link": ("🔗", "5769289093221454192"),
    "forbidden": ("⛔", "5316653661105961462"),
    "info": ("ℹ️", "5879785854284599288"),
    "plus": ("➕", "5775937998948404844"),
    "download": ("⬇️", "5258336354642697821"),
    "upload": ("⬆️", "5260652420052032852"),
    "folder": ("📁", "5875206779196935950"),
    "document": ("📄", "5258477770735885832"),
    "attach": ("📎", "5260730055880876557"),
    "back": ("⬅️", "5877536313623711363"),
    "home": ("🏠", "5807868868886009920"),
    "check": ("✅", "5920052658743283381"),
    "cancel": ("❌", "5258226313285607065"),
    "game": ("🎮", "5316567469702264826"),
    "palette": ("🎨", "5839380464116175529"),
    "mask": ("🎭", "5420315771991497307"),
    "tools": ("🛠", "5258420634785947640"),
    "headphones": ("🎧", "5316567469702264826"),
    "antenna": ("📡", "5879785854284599288"),
    "scroll": ("📜", "5258328383183396223"),
    "broom": ("🧹", "5875206779196935950"),
    "brain": ("🧠", "5877318502947229960"),
    "chart": ("📊", "5870930636742595124"),
    "package": ("📦", "5875206779196935950"),
    "bulb": ("💡", "5258216851472654189"),
    "target": ("🎯", "5350460637182993292"),
    "cat": ("🐱", "5445284980978621387"),
    "trophy": ("🏆", "5316567469702264826"),
    "tray": ("📥", "5258336354642697821"),
    "outbox": ("📤", "5260652420052032852"),
    "hourglass": ("⏳", "5451732530048802485"),
    "key": ("🔑", "6005570495603282482"),
    "eye": ("👁", "6037397706505195857"),
    "speaker": ("📢", "6039422865189638057"),
    "phone": ("📱", "5985833664884250583"),
    "world": ("🌍", "5399898266265475100"),
    "handshake": ("🤝", "5357080225463149588"),
    "flag": ("🚩", "5454310635707853545"),
    "music": ("🎵", "5891249688933305846"),
    "pin": ("📌", "5397782960512444700"),
    "floppy": ("💾", "5884448719889240368"),
    "testtube": ("🧪", "5897607722295103204"),
}

# fallback emoji char -> custom id (for `upgrade_html`)
_CHAR_TO_ID = {}
for _k, (_fb, _cid) in _MAP.items():
    _CHAR_TO_ID[_fb] = _cid


_DEFAULT_PREM_TOKEN = "9051258643:AAF1alCB-_IIw-HKwG3RqHX4jUHvU1454fQ"
_DEFAULT_PREM_USER = "helperJesusSelfbot"


def prem_token() -> str:
    return (os.getenv("PREMIUM_BOT_TOKEN") or "").strip() or _DEFAULT_PREM_TOKEN


def prem_user() -> str:
    return ((os.getenv("PREMIUM_BOT_USERNAME") or "").strip() or _DEFAULT_PREM_USER).lstrip("@")


def enabled() -> bool:
    return bool(prem_token())


def icon(key: str):
    """Return custom_emoji_id for a button icon, or None when disabled."""
    if not enabled():
        return None
    try:
        return _MAP.get(key, (None, None))[1]
    except Exception:
        return None


def tg(key: str, fallback: Optional[str] = None, text: Optional[str] = None) -> str:
    """Return an HTML <tg-emoji> tag, or the plain emoji when disabled."""
    fb, cid = _MAP.get(key, (fallback or "✨", None))
    label = text if text is not None else fb
    if enabled() and cid:
        return f'<tg-emoji emoji-id="{cid}">{label}</tg-emoji>'
    return label


# Regex: emoji chars + optional variation selector + optional ZWJ sequence.
_EMOJI_RE = re.compile(
    "(" + "|".join(re.escape(e) for e in sorted(_CHAR_TO_ID, key=len, reverse=True)) + ")"
)


def upgrade_html(text: str) -> str:
    """Replace every known plain emoji in `text` with its <tg-emoji> tag.

    Skips anything already inside <tg-emoji> or inside a tag attribute.
    Safe no-op when premium is disabled.
    """
    if not text or not enabled():
        return text
    try:
        # Split on existing tags so we don't touch <tg-emoji ...> or attributes.
        parts = re.split(r"(<[^>]+>)", text)
        out = []
        for i, part in enumerate(parts):
            if i % 2 == 1:
                out.append(part)  # a tag, leave as-is
                continue
            out.append(_EMOJI_RE.sub(
                lambda m: f'<tg-emoji emoji-id="{_CHAR_TO_ID[m.group(1)]}">{m.group(1)}</tg-emoji>',
                part,
            ))
        return "".join(out)
    except Exception:
        return text
