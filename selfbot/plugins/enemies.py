"""Enemies plugin.

- `.تنظیم دشمن` (reply to a user) → adds that user to your enemy list.
- `.افزودن فحش <text>` → adds a custom curse to your curse pool.
- On every message from an enemy (in private or group), replies with a random curse from the pool.
Per-user: each user has their own enemy list and curse list.
"""
import asyncio
import random
import logging
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.enemies")

SIGNATURE = "🛡 Jesus Self | دشمنان"


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)
    _me_id = {"v": None}
    # Shared caches so add/remove handlers can invalidate them.
    _curse_cache = {}  # uid -> (list, ts)
    _ENEMY_CACHE = {}  # (uid, sender_id) -> (bool, ts)
    _CURSE_CACHE_TTL = 120
    _ENEMY_CACHE_TTL = 300

    async def _own_id():
        if _me_id["v"] is None:
            try:
                me = await client.get_me()
                _me_id["v"] = me.id
            except Exception:
                pass
        return _me_id["v"]

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}تنظیم دشمن(?:\s+(.+))?$"))
    async def set_enemy(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            return
        arg = (event.pattern_match.group(1) or "").strip()
        target = None
        tname = "نامشخص"
        try:
            if event.is_reply:
                replied = await event.get_reply_message()
                target = replied.sender_id
                try:
                    tsender = await replied.get_sender()
                    tname = getattr(tsender, "first_name", None) or "نامشخص"
                except Exception:
                    pass
            elif arg:
                # Try numeric ID first
                cleaned = arg.lstrip("@")
                if cleaned.lstrip("-").isdigit():
                    target = int(cleaned)
                    try:
                        ent = await client.get_entity(target)
                        tname = getattr(ent, "first_name", None) or getattr(ent, "title", None) or tname
                    except Exception:
                        pass
                else:
                    try:
                        ent = await client.get_entity(cleaned)
                        target = ent.id
                        tname = getattr(ent, "first_name", None) or getattr(ent, "title", None) or cleaned
                    except Exception:
                        await event.edit(f"❌ کاربر <code>{arg}</code> پیدا نشد.", parse_mode="html")
                        return
            else:
                await event.edit("❌ یا روی پیام شخص ریپلای کن، یا یوزرنیم/آیدی عددی بده: <code>.تنظیم دشمن @username</code>", parse_mode="html")
                return
            if not target:
                await event.edit("❌ نتوانستم کاربر هدف را تشخیص بدهم.")
                return
            if target == uid:
                await event.edit("😅 نمی‌تونی خودت رو دشمن کنی!")
                return
            from bot.database import add_enemy
            await add_enemy(uid, target, tname)
            try:
                _ENEMY_CACHE.pop((uid, target), None)
            except Exception:
                pass
            await event.edit(
                f"☠️ <b>{tname}</b> (<code>{target}</code>) به لیست دشمنان اضافه شد.\n\n"
                f"{SIGNATURE}",
                parse_mode="html",
            )
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}حذف دشمن(?:\s+(.+))?$"))
    async def remove_enemy_cmd(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            return
        arg = (event.pattern_match.group(1) or "").strip()
        target = None
        tname = "نامشخص"
        try:
            if event.is_reply:
                replied = await event.get_reply_message()
                target = replied.sender_id
                try:
                    tsender = await replied.get_sender()
                    tname = getattr(tsender, "first_name", None) or "نامشخص"
                except Exception:
                    pass
            elif arg:
                cleaned = arg.lstrip("@")
                if cleaned.lstrip("-").isdigit():
                    target = int(cleaned)
                else:
                    try:
                        ent = await client.get_entity(cleaned)
                        target = ent.id
                        tname = getattr(ent, "first_name", None) or cleaned
                    except Exception:
                        await event.edit(f"❌ کاربر <code>{arg}</code> پیدا نشد.", parse_mode="html")
                        return
            else:
                await event.edit("❌ روی پیام شخص ریپلای کن، یا یوزرنیم/آیدی بده: <code>.حذف دشمن @username</code>", parse_mode="html")
                return
            if not target:
                await event.edit("❌ نتوانستم کاربر هدف را تشخیص بدهم.")
                return
            from bot.database import remove_enemy, get_enemies
            if not tname or tname == "نامشخص":
                for e in await get_enemies(uid):
                    if e["enemy_id"] == target:
                        tname = e["enemy_name"] or tname
                        break
            await remove_enemy(uid, target)
            await event.edit(
                f"✅ <b>{tname}</b> (<code>{target}</code>) از لیست دشمنان حذف شد.\n\n{SIGNATURE}",
                parse_mode="html",
            )
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پاکسازی لیست فحش$"))
    async def clear_curses_cmd(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            return
        try:
            from bot.database import clear_curses
            await clear_curses(uid)
            _curse_cache.pop(uid, None)
            await event.edit(f"🧹 تمام فحش‌های شما از لیست پاک شد.\n\n{SIGNATURE}", parse_mode="html")
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}اضافه کردن پک\s*(\d+)?$"))
    async def add_pack(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            return
        arg = (event.pattern_match.group(1) or "").strip()
        try:
            from selfbot.plugins.curse_packs import CURSE_PACKS, get_pack
        except Exception as e:
            await event.edit(f"❌ پک‌ها بارگذاری نشد: <code>{e}</code>", parse_mode="html")
            return
        if not arg:
            lines = ["📦 <b>پک‌های آمادهٔ فحش</b>", ""]
            for n in sorted(CURSE_PACKS.keys()):
                lines.append(f"• پک <b>{n}</b> — {len(CURSE_PACKS[n])} فحش")
            lines.append("")
            lines.append("برای افزودن: <code>.اضافه کردن پک 1</code>")
            await event.edit("\n".join(lines), parse_mode="html")
            return
        if not arg.isdigit():
            await event.edit("❌ شمارهٔ پک باید عدد باشد. مثال: <code>.اضافه کردن پک 1</code>", parse_mode="html")
            return
        n = int(arg)
        pack = get_pack(n)
        if not pack:
            await event.edit(f"❌ پک {n} وجود ندارد. پک‌های موجود: {', '.join(str(k) for k in sorted(CURSE_PACKS.keys()))}", parse_mode="html")
            return
        from bot.database import add_curse, get_curses
        added = 0
        skipped = 0
        try:
            existing = set(await get_curses(uid))
        except Exception:
            existing = set()
        for text in pack:
            if text in existing:
                skipped += 1
                continue
            try:
                await add_curse(uid, text)
                added += 1
            except Exception:
                skipped += 1
        _curse_cache.pop(uid, None)
        await event.edit(
            f"✅ <b>پک {n} اضافه شد</b>\n\n"
            f"➕ افزوده‌شده: <b>{added}</b>\n"
            f"⏭ تکراری/رد‌شده: <b>{skipped}</b>\n\n"
            f"حالا هر پیام از دشمنان با یک فحش از این لیست پاسخ داده می‌شود.\n\n{SIGNATURE}",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}افزودن فحش (.+)$"))
    async def add_curse(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            return
        text = event.pattern_match.group(1).strip()
        if not text:
            return
        from bot.database import add_curse
        try:
            await add_curse(uid, text)
            _curse_cache.pop(uid, None)
            await event.edit(
                f"✅ فحش به لیست شما اضافه شد:\n<blockquote>{text}</blockquote>\n\n{SIGNATURE}",
                parse_mode="html",
            )
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    _last_curse = {"t": 0.0}
    # Per-sender cooldown so different enemies do not share a single throttle.
    _last_by_user = {}

    async def _is_enemy_cached(uid, sender_id):
        import time as _t
        key = (uid, sender_id)
        hit = _ENEMY_CACHE.get(key)
        if hit and (_t.time() - hit[1]) < _ENEMY_CACHE_TTL:
            return hit[0]
        try:
            from bot.database import is_enemy
            val = bool(await is_enemy(uid, sender_id))
        except Exception as e:
            log.warning(f"enemy check failed: {e}")
            return False
        _ENEMY_CACHE[key] = (val, _t.time())
        if len(_ENEMY_CACHE) > 5000:
            _ENEMY_CACHE.clear()
        return val

    async def _get_curses_cached(uid):
        import time as _t
        hit = _curse_cache.get(uid)
        if hit and (_t.time() - hit[1]) < _CURSE_CACHE_TTL:
            return hit[0]
        try:
            from bot.database import get_curses
            lst = list(await get_curses(uid) or [])
        except Exception as e:
            log.warning(f"curse load failed: {e}")
            return []
        _curse_cache[uid] = (lst, _t.time())
        return lst

    @client.on(events.NewMessage(incoming=True))
    async def on_enemy_msg(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            return
        sender_id = event.sender_id
        if not sender_id or sender_id == uid:
            return
        if not await _is_enemy_cached(uid, sender_id):
            return
        curses = await _get_curses_cached(uid)
        if not curses:
            return
        curse = random.choice(curses)
        try:
            import time as _t
            now = _t.time()
            # 2s per-sender cooldown: fast but avoids spamming the same chat.
            last = _last_by_user.get(sender_id, 0.0)
            if now - last < 2.0:
                return
            _last_by_user[sender_id] = now
            # Tiny anti-flood jitter (0.15–0.5s) — enough to look natural but not slow.
            await asyncio.sleep(random.uniform(0.15, 0.5))
            await event.reply(curse)
        except Exception as e:
            log.warning(f"enemy reply failed: {e}")
