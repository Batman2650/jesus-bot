"""Casino plugin — fast concurrent throws that stop on a big win.

Telegram 🎰 dice values are 1..64. We stop as soon as a jackpot (64) or a
high-value roll (>= 43) appears, instead of running a slow endless loop.
"""
from telethon import events

from selfbot.config import config
from selfbot.plugins._cheat import throw_until


HIGH_VALUE = 43  # any roll at or above this is treated as a big win
JACKPOT_VALUE = 64


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}کازینو$"))
    async def casino_cmd(event: events.NewMessage.Event) -> None:
        chat_id = event.chat_id
        try:
            await event.delete()
        except Exception:
            pass
        # First phase: aim for the top result; stop early on a high win.
        ok = await throw_until(
            client, chat_id, "🎰", JACKPOT_VALUE,
            max_tries=600, concurrency=6, cleanup_batch=30,
        )
        if not ok:
            # Fallback: accept any high-value result instead of looping forever.
            ok = await throw_until(
                client, chat_id, "🎰", HIGH_VALUE,
                max_tries=200, concurrency=6, cleanup_batch=30,
            )
        if not ok:
            try:
                await client.send_message(chat_id, "❌ نتیجهٔ بزرگ نیامد (سقف تلاش).")
            except Exception:
                pass
