"""Casino plugin.

- `.کازینو`          → spins sequentially until a high score (value >= 43).
- `.کازینو فلک جک`   → maximum-speed spam: fires many casino dice in parallel
                       until a jackpot (3 identical 7s = value 64).
"""
import asyncio
from telethon import events
from telethon.tl.types import InputMediaDice
from selfbot.config import config

JACKPOT_VALUE = 43  # any 3 identical symbols (Telegram casino values 43..64 = triples)
HIGH_VALUE = 43     # high score threshold for classic .کازینو


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}کازینو$"))
    async def casino_cmd(event: events.NewMessage.Event) -> None:
        await event.delete()
        for _ in range(500):
            try:
                msg = await client.send_message(event.chat_id, file=InputMediaDice("🎰"))
                if msg and msg.media and hasattr(msg.media, "value"):
                    val = msg.media.value
                    if isinstance(val, int) and val >= HIGH_VALUE:
                        return
                asyncio.create_task(msg.delete())
            except Exception as e:
                print(f"Casino error: {e}")
                await asyncio.sleep(0.1)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}جک پات$"))
    async def casino_jackpot_cmd(event: events.NewMessage.Event) -> None:
        """Max-speed parallel casino spam until jackpot (three 7s)."""
        chat_id = event.chat_id
        reply_to = event.reply_to_msg_id if event.is_reply else None
        try:
            await event.delete()
        except Exception:
            pass

        stop = asyncio.Event()
        winner_msg = {"msg": None}
        casts = {"n": 0}

        async def cast_one():
            if stop.is_set():
                return
            try:
                msg = await client.send_message(chat_id, file=InputMediaDice("🎰"), reply_to=reply_to)
                casts["n"] += 1
                val = None
                if msg and getattr(msg, "media", None) and hasattr(msg.media, "value"):
                    val = msg.media.value
                if isinstance(val, int) and val >= JACKPOT_VALUE:
                    # Jackpot — keep this message, stop everything
                    winner_msg["msg"] = msg
                    stop.set()
                    return
                # Not a jackpot: delete IMMEDIATELY (await, not background)
                try:
                    await msg.delete()
                except Exception:
                    pass
            except Exception as e:
                msg_txt = str(e).lower()
                if "flood" in msg_txt or "wait" in msg_txt:
                    await asyncio.sleep(1.5)
                else:
                    await asyncio.sleep(0.02)

        async def _safe_delete(msg):
            try:
                await msg.delete()
            except Exception:
                pass

        CONCURRENCY = 5  # تعداد کمتر برای پایداری و عدم FloodWait
        active_tasks = set()

        # حلقه اصلی: تا زمانی که جک‌پات پیدا نشده، تسک جدید بساز
        while not stop.is_set():
            # اگر تعداد تسک‌های فعال کمتر از CONCURRENCY است، تسک جدید اضافه کن
            while len(active_tasks) < CONCURRENCY and not stop.is_set():
                t = asyncio.create_task(cast_one())
                active_tasks.add(t)
            # منتظر بمان تا حداقل یک تسک تمام شود
            if not active_tasks:
                break
            done, active_tasks = await asyncio.wait(active_tasks, return_when=asyncio.FIRST_COMPLETED)
            # تسک‌های تمام‌شده را پاک کن
            for t in done:
                if t.exception():
                    print(f"[CASINO] task error: {t.exception()}")

        # وقتی جک‌پات پیدا شد، همه تسک‌های باقی‌مانده را لغو کن
        for t in active_tasks:
            t.cancel()

        # اطمینان از اینکه پیام برنده باقی می‌ماند و بقیه پاک شده‌اند (اختیاری)
        # (حذف بقیه در cast_one انجام شده)
