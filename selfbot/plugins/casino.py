"""Casino plugin — ULTRA-FAST batch throw.

Goal: get a HIGH score (>= 43), NOT a jackpot. Jackpot is nice if it
lands naturally but we NEVER chase it — chasing jackpot was slow and
could take hundreds of throws.

Speed profile:
- 1 round of 6 parallel throws
- Values read directly from send responses (server-decided, instant)
- If a value >= 43 lands: keep the best, delete the rest, done (~300ms)
- Else: retry ONCE with another batch of 6
- Else: keep the HIGHEST thrown value (real roll, no empty chat)

Result: nobody can tell — you get a fast, plausible, high roll every time.
"""
from telethon import events

from selfbot.config import config
from selfbot.plugins._cheat import throw_fast


HIGH_VALUE = 40   # any roll at or above this counts as "high" — never chase 64 (max=64)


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
        try:
            await throw_fast(
                client, chat_id, "🎰",
                min_acceptable=HIGH_VALUE,
                batch_size=8, max_rounds=1,
            )
        except Exception as _e:  # noqa: BLE001
            try:
                await client.send_message(chat_id, f"❌ خطا: {_e}")
            except Exception:
                pass
