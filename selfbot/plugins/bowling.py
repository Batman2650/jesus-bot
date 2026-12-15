"""Bowling plugin: `.بولینگ` throws a bowling ball until it gets a strike (value 6)."""
from telethon import events

from selfbot.config import config
from selfbot.plugins._cheat import throw_fast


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
        try:
            await throw_fast(
                client, chat_id, "🎳",
                exact=6, batch_size=8, max_rounds=1,
            )
        except Exception as _e:  # noqa: BLE001
            try:
                await client.send_message(chat_id, f"❌ خطا: {_e}")
            except Exception:
                pass
