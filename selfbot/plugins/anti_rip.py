"""Anti-Rip plugin: manual panic + flood watcher install + Saved Messages notices.

Commands:
- `.پنیک [minutes]`     → Enter Silent Mode immediately (default = AI risk-based)
- `.پنیک خاموش`         → Exit Silent Mode immediately
- `.ضد ریپ`              → Show current status / remaining time

The flood watcher is installed by the manager on client start. This plugin
only wires the user-facing commands and a small background task that checks
for silent-mode release to send the «آزاد شدی» message.
"""
import asyncio
import logging

from telethon import events

from bot.anti_rip import (
    enter_quiet, exit_quiet, is_quiet, quiet_remaining,
    install_flood_watcher, check_release, is_enabled,
)
from selfbot.config import config

log = logging.getLogger("selfbot.anti_rip")
SIG = "🛑 Jesus Self | Anti-Rip"


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)
    me_id = {"v": None}

    async def _uid():
        if me_id["v"] is None:
            try:
                me = await client.get_me()
                me_id["v"] = me.id
                install_flood_watcher(client, me.id)
            except Exception:
                return None
        return me_id["v"]

    # Install watcher + start release-watcher task
    async def _boot():
        uid = await _uid()
        if not uid:
            return
        try:
            while True:
                await asyncio.sleep(30)
                try:
                    if is_quiet(uid):
                        continue
                    # If quiet just ended, check_release sends the notification.
                    await check_release(uid)
                except Exception:
                    pass
        except asyncio.CancelledError:
            return

    try:
        asyncio.get_event_loop().create_task(_boot())
    except Exception:
        pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پنیک(?:\s+(.+))?$"))
    async def _panic_cmd(event: events.NewMessage.Event) -> None:
        uid = await _uid()
        if not uid:
            return
        if not await is_enabled(uid):
            await event.edit(
                f"⚠️ <b>Anti-Rip خاموش است.</b>\n\n"
                f"برای فعال‌سازی به پنل → «🛡 ضد ریپ» برو.\n\n{SIG}",
                parse_mode="html",
            )
            return
        arg = (event.pattern_match.group(1) or "").strip().lower()
        if arg in ("خاموش", "off", "0", "stop"):
            await exit_quiet(uid, notify=True)
            await event.edit(
                f"✅ <b>حالت سایلنت خاموش شد.</b>\nهمه‌ی فرایندها از سر گرفته می‌شوند.\n\n{SIG}",
                parse_mode="html",
            )
            return
        minutes = None
        if arg:
            try:
                minutes = max(1, min(60, int(arg)))
            except ValueError:
                minutes = None
        total = await enter_quiet(uid, minutes, reason="manual_panic")
        await event.edit(
            f"🛑 <b>حالت سایلنت روشن شد</b>\n\n"
            f"⏱ مدت: <b>{total}</b> دقیقه\n"
            f"🛡 همه‌ی فرایندها موقتاً متوقف شدند.\n"
            f"📩 جزئیات کامل (زمان شروع، تاریخ شمسی/میلادی و زمان رفع محدودیت) به Saved Messages فرستاده شد.\n\n"
            f"برای خاموش کردن دستی: <code>{p}پنیک خاموش</code>\n\n{SIG}",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:ضد ریپ|antirip)$"))
    async def _status_cmd(event: events.NewMessage.Event) -> None:
        uid = await _uid()
        if not uid:
            return
        enabled = await is_enabled(uid)
        if not enabled:
            await event.edit(
                f"🔴 <b>Anti-Rip خاموش است</b>\n\n"
                f"برای فعال‌سازی به پنل → «🛡 ضد ریپ» برو.\n\n{SIG}",
                parse_mode="html",
            )
            return
        if is_quiet(uid):
            rem = quiet_remaining(uid)
            mm, ss = divmod(rem, 60)
            await event.edit(
                f"🛑 <b>Anti-Rip فعال است (در حال سایلنت)</b>\n\n"
                f"⏱ باقی‌مانده: <b>{mm}:{ss:02d}</b>\n"
                f"برای خاموش کردن: <code>{p}پنیک خاموش</code>\n\n{SIG}",
                parse_mode="html",
            )
        else:
            await event.edit(
                f"🟢 <b>Anti-Rip در حالت آماده‌باش</b>\n\n"
                f"اگر تلگرام خطای FloodWait/PeerFlood پشت‌سرهم بدهد، خودکار فعال می‌شود.\n"
                f"برای فعال‌سازی دستی: <code>{p}پنیک 30</code>\n\n{SIG}",
                parse_mode="html",
            )
