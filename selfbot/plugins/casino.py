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

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}جک پات$"))
    async def casino_jackpot_cmd(event: events.NewMessage.Event) -> None:
        chat_id = event.chat_id
        reply_to = event.reply_to_msg_id if event.is_reply else None
        try:
            await event.delete()
        except Exception:
            pass

        while True:
            # ارسال ۱۰ تاس به صورت همزمان
            tasks = []
            for _ in range(10):
                tasks.append(client.send_message(chat_id, file=InputMediaDice("🎰"), reply_to=reply_to))
            sent = await asyncio.gather(*tasks, return_exceptions=True)

            # صبر برای انیمیشن
            await asyncio.sleep(2.5)

            winner = None
            losers = []
            for msg in sent:
                if isinstance(msg, Exception):
                    continue
                try:
                    updated = await client.get_messages(chat_id, ids=msg.id)
                    if updated and getattr(updated, "dice", None):
                        val = updated.dice.value
                        if val in JACKPOT_VALUES:
                            winner = updated
                        else:
                            losers.append(updated)
                except Exception:
                    pass

            # اگر جک‌پات پیدا شد، برنده را نگه دار و از حلقه خارج شو
            if winner:
                for m in losers:
                    try:
                        await m.delete()
                    except Exception:
                        pass
                break
            else:
                # اگر جک‌پات نبود، همه را حذف کن و دوباره تلاش کن
                for m in losers:
                    try:
                        await m.delete()
                    except Exception:
                        pass
                # کمی صبر قبل از دور بعد
                await asyncio.sleep(0.5)
