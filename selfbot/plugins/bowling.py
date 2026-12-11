"""Bowling plugin: `.بولینگ` throws a bowling ball until it gets a strike (value 6)."""
from telethon import events

from selfbot.config import config
from selfbot.plugins._cheat import throw_until


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}بولینگ$"))
    async def bowling_cmd(event: events.NewMessage.Event) -> None:
        chat_id = event.chat_id
        try:
            await event.delete()
        except Exception:
            pass
        ok = await throw_until(client, chat_id, "🎳", 6, max_tries=400, concurrency=5)
        if not ok:
            try:
                await client.send_message(chat_id, "❌ استرایک نیامد (سقف تلاش).")
            except Exception:
                pass
