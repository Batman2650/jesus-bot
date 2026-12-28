"""Anti-Rip plugin — v3 (AI decides all timing, no manual minutes).

Commands:
- `.پنیک`            → Force Silent Mode NOW (AI decides duration)
- `.پنیک خاموش`      → Exit Silent Mode immediately
- `.ضد ریپ`           → Show status

The user cannot set a duration. Only on/off.
"""
import asyncio
import logging

from telethon import events

from bot.anti_rip import (
    enter_quiet, exit_quiet, is_quiet, quiet_remaining,
    install_flood_watcher, check_release, is_enabled, ai_monitor_loop,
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

    # Boot: install watcher, start continuous AI monitor + release watcher.
    async def _boot():
        uid = await _uid()
        if not uid:
            return
        try:
            asyncio.get_event_loop().create_task(ai_monitor_loop(uid))
        except Exception:
            pass
        try:
            while True:
                await asyncio.sleep(30)
                try:
                    if is_quiet(uid):
                        continue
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
        if arg:
            # No manual time allowed — reject any numeric argument.
            await event.edit(
                f"⚠️ <b>تنظیم دستی زمان مجاز نیست.</b>\n\n"
                f"مدت سایلنت کاملاً توسط هوش مصنوعی بر اساس سطح خطر تعیین می‌شود.\n"
                f"فقط دستور <code>{p}پنیک</code> (بدون عدد) را بفرست.\n\n{SIG}",
                parse_mode="html",
            )
            return
        total = await enter_quiet(uid, reason="manual_panic")
        await event.edit(
            f"🛑 <b>حالت سایلنت روشن شد (AI)</b>\n\n"
            f"⏱ مدت تعیین‌شده توسط AI: <b>{total}</b> دقیقه\n"
            f"🛡 همه‌ی فرایندها موقتاً متوقف شدند.\n"
            f"📩 جزئیات کامل به Saved Messages فرستاده شد.\n\n"
            f"برای خاموش کردن دستی: <code>{p}پنیک خاموش</code>\n\n{SIG}",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:ضد ریپ|antirip)(?:\s+(.+))?$"))
    async def _status_cmd(event: events.NewMessage.Event) -> None:
        uid = await _uid()
        if not uid:
            return
        arg = (event.pattern_match.group(1) or "").strip().lower()
        # ── .ضد ریپ روشن / .ضد ریپ خاموش ──
        if arg in ("روشن", "on", "1", "enable"):
            try:
                from bot.database import set_anti_rip_enabled as _sar
                await _sar(uid, True)
                await event.edit(
                    f"✅ <b>Anti-Rip روشن شد.</b>\n\n"
                    f"AI از این لحظه رفتار اکانت را رصد می‌کند و در صورت خطر واقعی، "
                    f"همه‌ی فرایندها را موقتاً متوقف می‌کند.\n\n{SIG}",
                    parse_mode="html",
                )
            except Exception as e:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            return
        if arg in ("خاموش", "off", "0", "disable"):
            try:
                from bot.database import set_anti_rip_enabled as _sar
                await _sar(uid, False)
                try:
                    await exit_quiet(uid, notify=False)
                except Exception:
                    pass
                await event.edit(
                    f"🔴 <b>Anti-Rip خاموش شد.</b>\n\n"
                    f"دیگر هیچ توقف خودکاری انجام نمی‌شود.\n\n{SIG}",
                    parse_mode="html",
                )
            except Exception as e:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            return
        # ── Status ──
        enabled = await is_enabled(uid)
        if not enabled:
            await event.edit(
                f"🔴 <b>Anti-Rip خاموش است</b>\n\n"
                f"برای روشن کردن: <code>{p}ضد ریپ روشن</code>\n"
                f"یا از پنل → «🛡 ضد ریپ»\n\n{SIG}",
                parse_mode="html",
            )
            return
        if is_quiet(uid):
            rem = quiet_remaining(uid)
            mm, ss = divmod(rem, 60)
            await event.edit(
                f"🛑 <b>Anti-Rip فعال است (در حال سایلنت)</b>\n\n"
                f"⏱ باقی‌مانده (AI): <b>{mm}:{ss:02d}</b>\n"
                f"برای خاموش کردن دستی: <code>{p}پنیک خاموش</code>\n"
                f"برای خاموش کردن کل قابلیت: <code>{p}ضد ریپ خاموش</code>\n\n{SIG}",
                parse_mode="html",
            )
        else:
            await event.edit(
                f"🟢 <b>Anti-Rip در حالت آماده‌باش</b>\n\n"
                f"AI به‌طور دائم رفتار اکانت را رصد می‌کند.\n"
                f"• روشن/خاموش: <code>{p}ضد ریپ روشن</code> / <code>{p}ضد ریپ خاموش</code>\n"
                f"• فعال‌سازی دستی فوری: <code>{p}پنیک</code>\n\n{SIG}",
                parse_mode="html",
            )
