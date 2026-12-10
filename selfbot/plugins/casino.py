"""Casino plugin — optimized for speed and correctness."""
import asyncio
from telethon import events
from telethon.tl.types import InputMediaDice
from selfbot.config import config

# Telegram casino 🎰 dice value range is 1..64; the three-7s jackpot is 64.
JACKPOT_VALUE = 64


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}کازینو$"))
    async def casino_cmd(event: events.NewMessage.Event) -> None:
        chat_id = event.chat_id
        try:
            await event.delete()
        except Exception:
            pass
        max_tries = 300
        for _ in range(max_tries):
            try:
                sent = await client.send_message(chat_id, file=InputMediaDice("🎰"))
            except Exception:
                await asyncio.sleep(0.5)
                continue
            await asyncio.sleep(4.0)
            try:
                fresh = await client.get_messages(chat_id, ids=sent.id)
            except Exception:
                fresh = None
            val = None
            if fresh and getattr(fresh, "dice", None):
                val = getattr(fresh.dice, "value", None)
            if val == JACKPOT_VALUE:
                return
            try:
                await client.delete_messages(chat_id, [sent.id])
            except Exception:
                pass


