"""Dice plugin: `.تاس <1-6>` throws a dice until it lands on the desired number.

Uses the shared fast engine (value read from the send response, concurrent
throws, FloodWait-aware) instead of waiting ~4s per throw.
"""
from telethon import events

from selfbot.config import config
from selfbot.plugins._cheat import throw_fast


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}تاس ([1-6])$"))
    async def dice_cmd(event: events.NewMessage.Event) -> None:
        desired = int(event.pattern_match.group(1))
        chat_id = event.chat_id
        try:
            await event.delete()
        except Exception:
            pass
        try:
            await throw_fast(
                client, chat_id, "🎲",
                exact=desired,
                batch_size=8, max_rounds=1,
            )
        except Exception as _e:  # noqa: BLE001
            try:
                await client.send_message(chat_id, f"❌ خطا: {_e}")
            except Exception:
                pass
