"""Casino plugin — rewritten for reliability."""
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
                val = None
                if msg and getattr(msg, "media", None) and hasattr(msg.media, "value"):
                    val = msg.media.value
                if isinstance(val, int) and val in JACKPOT_VALUES:
                    return
                try:
                    await msg.delete()
                except Exception:
                    pass
            except Exception as e:
                msg_txt = str(e).lower()
                if "flood" in msg_txt or "wait" in msg_txt:
                    await asyncio.sleep(1.5)
                else:
                    await asyncio.sleep(0.1)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}جک پات$"))
    async def casino_jackpot_cmd(event: events.NewMessage.Event) -> None:
        chat_id = event.chat_id
        reply_to = event.reply_to_msg_id if event.is_reply else None
        try:
            await event.delete()
        except Exception:
            pass

        stop = asyncio.Event()
        winner_msg = None
        attempts = 0
        lock = asyncio.Lock()
        sent_messages = []  # برای جمع‌آوری همه پیام‌ها

        async def spin_once():
            nonlocal winner_msg, attempts
            if stop.is_set():
                return
            try:
                msg = await client.send_message(
                    chat_id, file=InputMediaDice("🎰"), reply_to=reply_to
                )
                async with lock:
                    attempts += 1
                    sent_messages.append(msg)
                # صبر کن تا انیمیشن تاس تمام شود و مقدار نهایی تنظیم شود
                await asyncio.sleep(2.0)
                # دوباره پیام را دریافت کن تا مقدار به‌روزشده را بگیری
                try:
                    updated_msg = await client.get_messages(chat_id, ids=msg.id)
                except Exception:
                    updated_msg = msg
                val = None
                if updated_msg and getattr(updated_msg, "dice", None) and hasattr(updated_msg.dice, "value"):
                    val = updated_msg.dice.value
                elif updated_msg and getattr(updated_msg, "media", None) and hasattr(updated_msg.media, "value"):
                    val = updated_msg.media.value
                if isinstance(val, int) and val in JACKPOT_VALUES:
                    winner_msg = updated_msg
                    stop.set()
                    return
            except Exception as e:
                msg_txt = str(e).lower()
                if "flood" in msg_txt or "wait" in msg_txt:
                    await asyncio.sleep(1.5)
                else:
                    await asyncio.sleep(0.02)

        async def worker():
            while not stop.is_set():
                await spin_once()
                await asyncio.sleep(0.01)

        workers = [asyncio.create_task(worker()) for _ in range(5)]
        await asyncio.gather(*workers, return_exceptions=True)

        # پس از توقف، همه پیام‌های ارسال‌شده به‌جز برنده را حذف کن
        for msg in sent_messages:
            if msg.id != winner_msg.id if winner_msg else False:
                try:
                    await msg.delete()
                except Exception:
                    pass
