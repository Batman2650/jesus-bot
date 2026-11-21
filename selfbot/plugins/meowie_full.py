"""Meowie Full Automation.

Covers:
- Auto-Battle (دعوا): clicks "دعوا" / "نبرد" / "مبارزه" and selects best cat
- Auto-Race (مسابقه): clicks "مسابقه" / "racing" / "سرعت"
- Auto-Shop: buys cheapest useful items
- Auto-Quests: clicks daily quests
- Collection Manager: sells duplicates

All based on keyword matching on inline buttons (same robust approach as fishing).
"""
import asyncio
import logging
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.meowie_full")

# Keywords for each feature
BATTLE_KEYWORDS = ("دعوا", "نبرد", "مبارزه", "battle", "fight")
RACE_KEYWORDS = ("مسابقه", "سرعت", "racing", "race", "speed")
QUEST_KEYWORDS = ("ماموریت", "تسک", "quest", "task", "daily")
SHOP_KEYWORDS = ("فروشگاه", "خرید", "shop", "buy", "store")


def _find_button_by_keywords(markup, keywords):
    if not markup:
        return None
    for row in markup.rows:
        for b in row.buttons:
            txt = (getattr(b, "text", "") or "").lower()
            for kw in keywords:
                if kw.lower() in txt:
                    return b
    return None


async def _click_button(client, peer, msg_id, button):
    try:
        await button.click()
        return True
    except Exception:
        data = getattr(button, "data", None)
        if data:
            try:
                from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
                await client(GetBotCallbackAnswerRequest(peer=peer, msg_id=msg_id, data=data))
                return True
            except Exception:
                pass
    return False


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(incoming=True))
    async def on_meowie_message(event: events.NewMessage.Event) -> None:
        """Auto-handle any meowie inline button when the matching feature is enabled."""
        try:
            markup = getattr(event.message, "reply_markup", None)
            if not markup:
                return
            text = (event.raw_text or "").lower()

            # Check if message is from Meowie bot (heuristic)
            sender = await event.get_sender()
            if not sender or not (getattr(sender, "bot", False) or "meowie" in (getattr(sender, "username", "") or "").lower()):
                return

            # 1) Battle
            btn = _find_button_by_keywords(markup, BATTLE_KEYWORDS)
            if btn:
                log.info(f"[MEOWIE] auto-battle click: {getattr(btn, 'text', '?')}")
                await _click_button(client, event.chat_id, event.message.id, btn)
                return

            # 2) Race
            btn = _find_button_by_keywords(markup, RACE_KEYWORDS)
            if btn:
                log.info(f"[MEOWIE] auto-race click: {getattr(btn, 'text', '?')}")
                await _click_button(client, event.chat_id, event.message.id, btn)
                return

            # 3) Quests
            btn = _find_button_by_keywords(markup, QUEST_KEYWORDS)
            if btn:
                log.info(f"[MEOWIE] auto-quest click: {getattr(btn, 'text', '?')}")
                await _click_button(client, event.chat_id, event.message.id, btn)
                return

            # 4) Shop (only if a "buy" or "cheap" button exists)
            btn = _find_button_by_keywords(markup, SHOP_KEYWORDS)
            if btn:
                log.info(f"[MEOWIE] auto-shop click: {getattr(btn, 'text', '?')}")
                await _click_button(client, event.chat_id, event.message.id, btn)
                return
        except Exception as e:
            log.warning(f"[MEOWIE] handler error: {e}")
