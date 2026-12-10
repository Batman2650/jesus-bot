"""Dice plugin: `.تاس <1-6>` throws a dice until it lands on the desired number."""
import asyncio
from telethon import events
from telethon.tl.types import InputMediaDice
from selfbot.config import config

def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}تاس ([1-6])$"))
    async def dice_cmd(event: events.NewMessage.Event) -> None:
        desired = int(event.pattern_match.group(1))
        await event.delete()
        max_tries = 200
        for _ in range(max_tries):
            try:
                msg = await client.send_message(event.chat_id, file=InputMediaDice("🎲"))
            except Exception:
                await asyncio.sleep(0.5)
                continue
            # The rolled value is only available after Telegram finishes the animation
            await asyncio.sleep(4.0)
            try:
                fresh = await client.get_messages(event.chat_id, ids=msg.id)
            except Exception:
                fresh = None
            value = None
            if fresh and getattr(fresh, "dice", None):
                value = getattr(fresh.dice, "value", None)
            if value == desired:
                return
            try:
                await client.delete_messages(event.chat_id, [msg.id])
            except Exception:
                pass
        await client.send_message(event.chat_id, f"❌ بعد از {max_tries} تلاش، عدد {desired} نیامد!")
