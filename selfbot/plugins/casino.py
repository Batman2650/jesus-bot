"""Casino plugin — optimized for speed and correctness."""
import asyncio
from telethon import events
from telethon.tl.types import InputMediaDice
from selfbot.config import config

JACKPOT_VALUES = (1, 2, 3, 4)  # three identical symbols in Telegram casino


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
        for _ in range(500):
            try:
                msg = await client.send_message(chat_id, file=InputMediaDice("🎰"))
                await asyncio.sleep(1.5)
                msg = await client.get_messages(chat_id, ids=msg.id)
                val = None
                if msg and getattr(msg, "dice", None) and hasattr(msg.dice, "value"):
                    val = msg.dice.value
                if isinstance(val, int) and val in JACKPOT_VALUES:
                    return
                await msg.delete()
            except Exception as e:
                await asyncio.sleep(0.1)


