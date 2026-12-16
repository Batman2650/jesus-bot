"""Management plugin (fixed regex + topic-aware delete + proper mute/lock/secretary/spam)."""
import asyncio
import logging
import time
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.management")
SIG = "🛡 Jesus Self | مدیریت"

# Owner-activity tracker: uid -> unix timestamp of the last OUTGOING message.
# Smart secretary uses this (plus Telegram user.status) to decide whether the
# owner is online. If online, the secretary stays silent and lets the human reply.
_OWNER_LAST_OUTGOING = {}


def register(client) -> None:
    p = config.PREFIX
    ep = __import__("re").escape(p)
    _me = {"id": None}

    async def _own_id():
        if _me["id"] is None:
            try:
                me = await client.get_me()
                _me["id"] = me.id
            except Exception:
                pass
        return _me["id"]

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}پاکسازی تاپیک$"))
    async def cmd_wipe_topic(event: events.NewMessage.Event) -> None:
        log.info(f"[WIPE] triggered chat_id={event.chat_id} raw_reply_to={getattr(event.message, 'reply_to', None)}")
        chat_id = event.chat_id
        # Detect current topic (must be a forum topic)
        topic_id = None
        rt = getattr(event.message, "reply_to", None)
        if rt is not None:
            forum_flag = getattr(rt, "forum_topic", False)
            top = getattr(rt, "reply_to_top_id", None)
            sub = getattr(rt, "reply_to_msg_id", None)
            log.info(f"[WIPE] forum_topic={forum_flag} top_id={top} sub_id={sub}")
            # In forum groups, being inside a topic always has forum_topic=True or reply_to_top_id set
            if top is not None:
                topic_id = top
            elif forum_flag and sub is not None:
                topic_id = sub
        log.info(f"[WIPE] resolved topic_id={topic_id} (None means General)")
        try:
            await event.delete()
        except Exception:
            pass
        is_general = topic_id is None
        target_label = "تاپیک اصلی (General)" if is_general else "تاپیک جاری"

        status_msg = None
        try:
            if topic_id:
                status_msg = await client.send_message(
                    chat_id,
                    f"🧹 در حال پاکسازی کامل {target_label}... لطفاً صبر کنید.\n\n{SIG}",
                    reply_to=topic_id,
                )
            else:
                status_msg = await client.send_message(
                    chat_id,
                    f"🧹 در حال پاکسازی کامل {target_label}... لطفاً صبر کنید.\n\n{SIG}",
                )
        except Exception as se:
            log.warning(f"[WIPE] send status failed (reply_to={topic_id}): {se}; retry without reply_to")
            try:
                status_msg = await client.send_message(
                    chat_id,
                    f"🧹 در حال پاکسازی کامل {target_label}... لطفاً صبر کنید.\n\n{SIG}",
                )
            except Exception as se2:
                log.warning(f"[WIPE] send status retry failed: {se2}")

        async def _flush(buf):
            """Delete up to 100 msgs with FloodWait retry. Returns count. Skips status_msg."""
            if not buf:
                return 0
            for attempt in range(3):
                try:
                    await client.delete_messages(chat_id, buf, revoke=True)
                    return len(buf)
                except Exception as exc:
                    emsg = str(exc).lower()
                    if "flood" in emsg or "wait" in emsg or "too many" in emsg:
                        import re as _r
                        mm = _r.search(r"(\d+)", str(exc))
                        wait = int(mm.group(1)) + 2 if mm else 15
                        log.warning(f"flood wait {wait}s")
                        await asyncio.sleep(wait)
                        continue
                    log.warning(f"delete chunk failed: {exc}")
                    return 0
            return 0

        total = 0
        buffer = []
        skip_ids = {getattr(event.message, "id", None)}
        if status_msg is not None:
            skip_ids.add(status_msg.id)
        try:
            # Use the ACTUAL entity from the event to preserve access_hash (bare chat_id can
            # cause GetReplies to return empty in some Telethon versions).
            try:
                entity = await event.get_chat()
            except Exception:
                try:
                    entity = await client.get_entity(chat_id)
                except Exception:
                    entity = chat_id
            log.info(f"[WIPE] entity type={type(entity).__name__} id={getattr(entity, 'id', '?')}")

            from telethon.tl.functions.messages import GetRepliesRequest

            async def _iterator_replies(peer, tid):
                offset_id = 0
                yielded = 0
                while True:
                    try:
                        res = await client(GetRepliesRequest(
                            peer=peer, msg_id=tid, offset_id=offset_id,
                            offset_date=None, add_offset=0, limit=100,
                            max_id=0, min_id=0, hash=0,
                        ))
                    except Exception as exc:
                        emsg = str(exc).lower()
                        if "flood" in emsg or "wait" in emsg:
                            import re as _r
                            mm = _r.search(r"(\d+)", str(exc))
                            await asyncio.sleep((int(mm.group(1)) if mm else 15) + 2)
                            continue
                        log.warning(f"GetReplies failed (msg_id={tid}): {exc}")
                        break
                    msgs = getattr(res, "messages", []) or []
                    log.info(f"[WIPE] GetReplies(msg_id={tid}) returned {len(msgs)} (offset={offset_id})")
                    if not msgs:
                        break
                    for m in msgs:
                        mid = getattr(m, "id", None)
                        if mid and mid not in skip_ids:
                            yield m
                            yielded += 1
                    offset_id = msgs[-1].id
                    if len(msgs) < 100:
                        break
                    await asyncio.sleep(0.1)
                log.info(f"[WIPE] topic iter yielded {yielded}")

            if is_general:
                async def _iterator():
                    async for m in client.iter_messages(entity, reverse=False):
                        r = getattr(m, "reply_to", None)
                        if r is not None and getattr(r, "forum_topic", False):
                            continue
                        if getattr(m, "id", None) in skip_ids:
                            continue
                        yield m
                it = _iterator()
            else:
                # Try GetReplies on the chat entity; if 0, retry on a re-fetched full entity.
                async def _try_replies():
                    async for m in _iterator_replies(entity, topic_id):
                        yield m
                it = _try_replies()

            async for msg in it:
                buffer.append(msg.id)
                if len(buffer) >= 100:
                    total += await _flush(buffer)
                    buffer = []
                    await asyncio.sleep(0.15)
            if buffer:
                total += await _flush(buffer)
                buffer = []

            # Fallback: if GetReplies gave 0 messages, try a direct IterMessages(reply_to=topic_id)
            if total == 0 and not is_general:
                log.info("[WIPE] fallback: iter_messages(reply_to=topic_id)")
                try:
                    async for msg in client.iter_messages(entity, reply_to=topic_id, limit=None):
                        mid = getattr(msg, "id", None)
                        if not mid or mid in skip_ids:
                            continue
                        buffer.append(mid)
                        if len(buffer) >= 100:
                            total += await _flush(buffer)
                            buffer = []
                            await asyncio.sleep(0.15)
                    if buffer:
                        total += await _flush(buffer)
                        buffer = []
                except Exception as e2:
                    log.warning(f"[WIPE] fallback iter failed: {e2}")

            # Fallback 2: if still 0, scan all messages and filter by reply_to_top_id == topic_id
            if total == 0 and not is_general:
                log.info("[WIPE] fallback2: scan all + filter by reply_to_top_id")
                try:
                    async for msg in client.iter_messages(entity, limit=None):
                        r = getattr(msg, "reply_to", None)
                        if r is None:
                            continue
                        mt = getattr(r, "reply_to_top_id", None) or (getattr(r, "reply_to_msg_id", None) if getattr(r, "forum_topic", False) else None)
                        if mt != topic_id:
                            continue
                        mid = getattr(msg, "id", None)
                        if not mid or mid in skip_ids:
                            continue
                        buffer.append(mid)
                        if len(buffer) >= 100:
                            total += await _flush(buffer)
                            buffer = []
                            await asyncio.sleep(0.15)
                    if buffer:
                        total += await _flush(buffer)
                        buffer = []
                except Exception as e3:
                    log.warning(f"[WIPE] fallback2 failed: {e3}")
        except Exception as e:
            log.warning(f"topic wipe error: {e}")

        # Update the status message with confirmation (or send a new one if status creation failed)
        body = f"✅ <b>پاکسازی {target_label} با موفقیت انجام شد</b> ({total} پیام)\n\n{SIG}"
        if status_msg is not None:
            try:
                await status_msg.edit(body, parse_mode="html")
                return
            except Exception as ee:
                log.warning(f"[WIPE] status edit failed: {ee}")
        try:
            await client.send_message(chat_id, body, parse_mode="html")
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}حذف(?:\s+(\d+))?$"))
    async def cmd_delete(event: events.NewMessage.Event) -> None:
        m = event.pattern_match
        n = m.group(1)
        chat_id = event.chat_id
        try:
            # Determine topic id (if inside a forum topic, not the main topic)
            topic_id = None
            rt = getattr(event.message, "reply_to", None)
            if rt is not None:
                if getattr(rt, "forum_topic", False):
                    topic_id = getattr(rt, "reply_to_top_id", None) or getattr(rt, "reply_to_msg_id", None)
            try:
                await event.delete()
            except Exception:
                pass

            if n:
                cnt = max(1, min(5000, int(n)))
                try:
                    entity = await event.get_chat()
                except Exception:
                    try:
                        entity = await client.get_entity(chat_id)
                    except Exception:
                        entity = chat_id
                skip_ids = {getattr(event.message, "id", None)}
                # Send status message first (visible feedback)
                status = None
                try:
                    if topic_id:
                        status = await client.send_message(chat_id, f"🧹 در حال پاکسازی {cnt} پیام...", reply_to=topic_id)
                    else:
                        status = await client.send_message(chat_id, f"🧹 در حال پاکسازی {cnt} پیام...")
                except Exception:
                    try:
                        status = await client.send_message(chat_id, f"🧹 در حال پاکسازی {cnt} پیام...")
                    except Exception:
                        status = None
                if status is not None:
                    skip_ids.add(status.id)

                ids = []
                scanned = 0
                try:
                    _iter = client.iter_messages(entity, limit=None)
                    async for msg in _iter:
                        scanned += 1
                        mid = getattr(msg, "id", None)
                        if not mid or mid in skip_ids:
                            continue
                        r = getattr(msg, "reply_to", None)
                        if topic_id:
                            mt = getattr(r, "reply_to_top_id", None) if r is not None else None
                            if mt is None and r is not None and getattr(r, "forum_topic", False):
                                mt = getattr(r, "reply_to_msg_id", None)
                            if mt != topic_id:
                                continue
                        else:
                            if r is not None and getattr(r, "forum_topic", False) and getattr(r, "reply_to_top_id", None) is not None:
                                continue
                        ids.append(mid)
                        if len(ids) >= cnt:
                            break
                except Exception as _iter_err:
                    log.warning(f"[DEL] iter failed: {_iter_err}")
                log.info(f"[DEL] topic={topic_id} collected={len(ids)} (want {cnt}) scanned={scanned}")
                # Delete in safe chunks of 100, with FloodWait retry
                deleted = 0
                for i in range(0, len(ids), 100):
                    chunk = ids[i:i+100]
                    for attempt in range(4):
                        try:
                            _res = await client.delete_messages(chat_id, chunk, revoke=True)
                            try:
                                _pc = getattr(_res, "pts_count", None)
                                if _pc is not None:
                                    deleted += max(0, int(_pc))
                                else:
                                    deleted += len(chunk)
                            except Exception:
                                deleted += len(chunk)
                            break
                        except Exception as exc:
                            emsg = str(exc).lower()
                            if "flood" in emsg or "wait" in emsg or "too many" in emsg:
                                import re as _r
                                mm = _r.search(r"(\d+)", str(exc))
                                wait = int(mm.group(1)) + 2 if mm else 10
                                log.warning(f"[DEL] flood wait {wait}s")
                                await asyncio.sleep(wait)
                                continue
                            log.warning(f"chunk delete failed: {exc}")
                            break
                    await asyncio.sleep(0.2)
                if deleted < len(ids):
                    body = (
                        f"🧹 <b>پاکسازی انجام شد</b> ({deleted} از {len(ids)} پیام)\n"
                        f"⚠️ بعضی پیام‌ها حذف نشدند — برای حذف پیام دیگران باید در گروه ادمین باشی.\n\n{SIG}"
                    )
                else:
                    body = f"🧹 <b>پاکسازی با موفقیت انجام شد</b> ({deleted} پیام)\n\n{SIG}"
                if status is not None:
                    try:
                        await status.edit(body, parse_mode="html")
                        return
                    except Exception:
                        pass
                try:
                    await client.send_message(chat_id, body, parse_mode="html")
                except Exception:
                    pass
                return

            if not event.is_reply:
                await client.send_message(
                    chat_id,
                    f"❌ روی یک پیام ریپلای کن و <code>{p}حذف</code> بزن، یا بنویس <code>{p}حذف 100</code>",
                    parse_mode="html",
                )
                return
            replied = await event.get_reply_message()
            if replied:
                await client.delete_messages(chat_id, [replied.id, event.id], revoke=True)
        except Exception as e:
            log.warning(f"delete failed: {e}")
            try:
                await client.send_message(chat_id, f"❌ حذف نشد: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}سکوت$"))
    async def cmd_mute(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        if not event.is_reply:
            await event.edit(f"❌ روی پیام کاربر ریپلای کن و <code>{p}سکوت</code> بزن.", parse_mode="html")
            return
        try:
            replied = await event.get_reply_message()
            target = replied.sender_id
            if not target or target == uid:
                await event.edit("❌ کاربر نامعتبر.")
                return
            name = "کاربر"
            try:
                s = await replied.get_sender()
                name = getattr(s, "first_name", None) or getattr(s, "title", None) or name
            except Exception:
                pass
            # In groups, verify we have admin rights to delete
            if not event.is_private:
                try:
                    perms = await client.get_permissions(event.chat_id, uid)
                    if not (getattr(perms, "delete_messages", False) or getattr(perms, "is_admin", False) or getattr(perms, "is_creator", False)):
                        await event.edit("⛔ شما دسترسی مورد نیاز (حذف پیام) را ندارید.")
                        return
                except Exception:
                    pass
            from bot.database import add_muted
            await add_muted(uid, target)
            await event.edit(
                f"🔇 <b>کاربر {name}</b> (<code>{target}</code>) با موفقیت سکوت شد.\n\n"
                f"<blockquote>از این به بعد پیام‌هایش فوراً حذف می‌شوند.</blockquote>\n\n{SIG}",
                parse_mode="html",
            )
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}حذف سکوت$"))
    async def cmd_unmute(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        if not event.is_reply:
            await event.edit(f"❌ روی پیام کاربر سکوت‌شده ریپلای کن و <code>{p}حذف سکوت</code> بزن.", parse_mode="html")
            return
        try:
            replied = await event.get_reply_message()
            target = replied.sender_id
            if not target or target == uid:
                await event.edit("❌ کاربر نامعتبر.")
                return
            name = "کاربر"
            try:
                s = await replied.get_sender()
                name = getattr(s, "first_name", None) or getattr(s, "title", None) or name
            except Exception:
                pass
            from bot.database import remove_muted
            await remove_muted(uid, target)
            await event.edit(
                f"🔊 <b>کاربر {name}</b> (<code>{target}</code>) از سکوت خارج شد.\n\n"
                f"<blockquote>از این به بعد پیام‌هایش حذف نمی‌شوند.</blockquote>\n\n{SIG}",
                parse_mode="html",
            )
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}بازکردن قفل پیوی$"))
    async def cmd_unlock_pv(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        from bot.database import set_setting
        try:
            await set_setting(uid, "lock_pv", 0)
            await event.edit(
                f"🔓 <b>قفل پیوی:</b> 🔴 غیرفعال (باز شد)\n\n"
                f"<blockquote>از این به بعد پیام‌های ورودی در پیوی حذف نمی‌شوند.</blockquote>\n\n{SIG}",
                parse_mode="html",
            )
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}قفل پیوی$"))
    async def cmd_lock_pv(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        from bot.database import toggle_setting
        try:
            new = await toggle_setting(uid, "lock_pv")
            st = "🟢 فعال" if new else "🔴 غیرفعال"
            await event.edit(
                f"🔒 <b>قفل پیوی:</b> {st}\n\n"
                f"<blockquote>وضعیت قفل پیوی شما اکنون {'فعال است — پیام‌های ورودی حذف می‌شوند' if new else 'غیرفعال است'}.</blockquote>\n\n{SIG}",
                parse_mode="html",
            )
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}منشی\s+(روشن|خاموش)$"))
    async def cmd_secretary(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        state = event.pattern_match.group(1)
        from bot.database import set_setting, get_setting
        on = 1 if state == "روشن" else 0
        txt = await get_setting(uid, "secretary_text")
        if on and not txt:
            await event.edit(f"⚠️ اول متن منشی را تنظیم کن: <code>{p}تنظیم متن منشی [متن]</code>", parse_mode="html")
            return
        await set_setting(uid, "secretary_on", on)
        tail = f"\n\n<blockquote>متن فعلی منشی:\n{txt}</blockquote>" if txt else ""
        await event.edit(
            f"🤖 <b>منشی:</b> {'🟢 روشن' if on else '🔴 خاموش'}{tail}\n\n{SIG}",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}تنظیم متن منشی (.+)$"))
    async def cmd_set_secretary_text(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        text = event.pattern_match.group(1).strip()
        if not text:
            return
        from bot.database import set_setting
        await set_setting(uid, "secretary_text", text)
        await event.edit(
            f"✅ متن منشی با موفقیت تنظیم شد:\n<blockquote>{text}</blockquote>\n\n{SIG}",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}تنظیم شخصیت منشی (.+)$"))
    async def cmd_set_secretary_persona(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        persona = event.pattern_match.group(1).strip()
        if not persona:
            return
        if len(persona) > 1500:
            await event.edit("⚠️ متن شخصیت خیلی طولانی است (حداکثر ۱۵۰۰ کاراکتر).", parse_mode="html")
            return
        from bot.database import set_secretary_persona
        await set_secretary_persona(uid, persona)
        preview = persona if len(persona) <= 100 else persona[:100] + "..."
        await event.edit(
            f"✅ <b>شخصیت منشی هوشمند تنظیم شد:</b>\n<blockquote>{preview}</blockquote>\n\n"
            f"حالا هر پیام خصوصی که به تو داده شود و آنلاین نباشی، با این شخصیت پاسخ داده می‌شود.\n\n{SIG}",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}منشی هوشمند\s+(روشن|خاموش)$"))
    async def cmd_smart_secretary(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            await event.edit("❌ ابتدا اکانت خود را متصل کنید.")
            return
        state = event.pattern_match.group(1)
        on = 1 if state == "روشن" else 0
        from bot.database import set_secretary_smart, get_secretary_persona
        persona = await get_secretary_persona(uid)
        if on and not persona:
            await event.edit(
                f"⚠️ اول شخصیت منشی هوشمند را تنظیم کن:\n"
                f"<code>{p}تنظیم شخصیت منشی [توضیح شخصیت]</code>",
                parse_mode="html",
            )
            return
        await set_secretary_smart(uid, on)
        tail = f"\n\n<blockquote>شخصیت فعلی: {persona[:120]}</blockquote>" if persona else ""
        await event.edit(
            f"🧠 <b>منشی هوشمند:</b> {'🟢 روشن' if on else '🔴 خاموش'}{tail}\n\n{SIG}",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}اسپم\s+(.+)$"))
    async def cmd_spam(event: events.NewMessage.Event) -> None:
        import os
        import asyncio as _aio
        from telethon.errors import FloodWaitError
        if (os.getenv("ROLE", "all") or "all").strip().lower() == "manage":
            await event.edit("⛔ دستور اسپم در میزبان مدیریت غیرفعال است.")
            return
        raw = event.pattern_match.group(1).strip()
        if not raw:
            return
        # Count may be leading (`.اسپم 100 سلام`) or trailing (`.اسپم سلام 100`).
        n = None
        text = raw
        head = raw.split(None, 1)
        if head and head[0].isdigit():
            n = int(head[0])
            text = head[1].strip() if len(head) > 1 else ""
        else:
            tail = raw.rsplit(None, 1)
            if len(tail) == 2 and tail[1].isdigit():
                n = int(tail[1])
                text = tail[0].strip()
        if n is None:
            n = 5
        n = max(1, min(100, n))
        if not text:
            return
        chat_id = event.chat_id
        # Detect forum topic so spam stays INSIDE the topic where the command was sent.
        spam_topic_id = None
        _srt = getattr(event.message, "reply_to", None)
        if _srt is not None and getattr(_srt, "forum_topic", False):
            spam_topic_id = getattr(_srt, "reply_to_top_id", None) or getattr(_srt, "reply_to_msg_id", None)
        try:
            await event.delete()
        except Exception:
            pass
        sent = 0
        attempts = 0
        max_attempts = n * 3 + 10
        batch = 8
        while sent < n and attempts < max_attempts:
            attempts += 1
            chunk = min(batch, n - sent)
            if spam_topic_id:
                _sends = [client.send_message(chat_id, text, reply_to=spam_topic_id) for _ in range(chunk)]
            else:
                _sends = [client.send_message(chat_id, text) for _ in range(chunk)]
            results = await _aio.gather(*_sends, return_exceptions=True)
            failed = False
            for r in results:
                if isinstance(r, FloodWaitError):
                    wait = getattr(r, "seconds", 5) or 5
                    log.warning("spam FloodWait %ss", wait)
                    await _aio.sleep(wait)
                    failed = True
                elif isinstance(r, Exception):
                    log.warning(f"spam error: {r}")
                    failed = True
                else:
                    sent += 1
            if failed:
                await _aio.sleep(0.3)
        try:
            if spam_topic_id:
                await client.send_message(chat_id, f"✅ اسپم با موفقیت به پایان رسید ({sent}/{n}) — {SIG}", reply_to=spam_topic_id)
            else:
                await client.send_message(chat_id, f"✅ اسپم با موفقیت به پایان رسید ({sent}/{n}) — {SIG}")
        except Exception:
            pass

    async def _is_owner_recently_online(client, uid, window_seconds=300):
        """Return True if the owner was recently active (within the last N seconds).

        Used to gate the smart secretary: only reply to incoming private
        messages when the owner is actually away. Checking `user.status`
        directly is unreliable (Telegram only updates it after activity), so
        we combine two signals:
          1) `user.status` is NOT a `UserStatusOffline` with a very recent `was_online`
          2) We sent an outgoing message recently (the handler for outgoing
             messages updates the last-seen timestamp in memory)
        """
        import time as _t
        # Signal 1: our in-memory activity tracker
        last_seen = _OWNER_LAST_OUTGOING.get(uid, 0)
        if last_seen and (_t.time() - last_seen) < window_seconds:
            return True
        # Signal 2: user.status from Telegram
        try:
            from telethon.tl.types import UserStatusOffline, UserStatusOnline
            ent = await client.get_entity(uid)
            st = getattr(ent, "status", None)
            if isinstance(st, UserStatusOnline):
                return True
            if isinstance(st, UserStatusOffline):
                was = getattr(st, "was_online", None)
                if was is not None:
                    from datetime import datetime, timezone
                    try:
                        age = (datetime.now(timezone.utc) - was).total_seconds()
                        if age < window_seconds:
                            return True
                    except Exception:
                        pass
        except Exception as _e:
            log.debug(f"[SEC] owner status check failed: {_e}")
        return False

    async def _reply_smart_private(client, uid, event):
        """Generate an AI reply using the user-defined persona.

        Full featured: persona-driven personality, web search, media vision
        (photo / sticker / GIF / video), per-sender memory, conversational
        (2-5 sentences, not robotic one-liners).
        """
        try:
            from bot.database import get_secretary_persona
            persona = await get_secretary_persona(uid)
            if not persona:
                return False

            # ONLY reply when the owner is actually offline. If they are online
            # right now, they will respond themselves — the secretary would
            # just steal the conversation and make it feel robotic.
            try:
                if await _is_owner_recently_online(client, uid, window_seconds=300):
                    log.debug(f"[SEC] owner {uid} is online; secretary will not reply")
                    return False
            except Exception as _oe:
                log.debug(f"[SEC] online-gate check failed: {_oe}")

            # Small human-like delay BEFORE typing so the reply does not look
            # instant/automated. 2-5s jitter.
            import asyncio as _aio2, random as _rnd
            await _aio2.sleep(_rnd.uniform(2.0, 5.0))
            try:
                from selfbot.plugins import jesus_ai as _jai
            except Exception as _e:
                log.warning(f"[SEC] jesus_ai import failed: {_e}")
                return False

            sender = event.sender_id
            mem_key = f"sec_{uid}_{sender}"
            try:
                mem = _jai._memory_get(mem_key)
            except Exception:
                mem = []

            # Persona-aware system prompt.
            system = (
                "You are replying to a private message, staying 100% inside the personality below. "
                "Answer in fluent Persian — same tone, style, and vibe as the personality. "
                "Be conversational and natural (2-5 sentences, more if the topic needs it). "
                "NOT terse, NOT robotic, NOT one-liner. Chat like a real person would. "
                "\n"
                "HARD RULES — read carefully:"
                "\n"
                "- NEVER say the person you are replying for is offline, unavailable, away, busy, 'will reply later', 'when he comes back', or anything like that."
                "- NEVER call yourself a secretary, assistant, auto-reply, or bot. You are just chatting."
                "- NEVER repeat the same sentence or the same opening twice. Vary your phrasing every single time — different words, different structure."
                "- NEVER use the same template like 'راستش رو بخوای' or 'خیالت راحت باشه' over and over. If you catch yourself reusing a phrase, change it."
                "- Keep the personality's warmth but never get stuck in 'I'll tell him' mode."
                "- You have live web results, real date/time, and prior conversation memory — use them naturally."
                "- If the user sends media (photo/sticker/GIF/video), react to it naturally based on the vision analysis."
                "- If you cannot do something, say so naturally. Never say 'as an AI'."
                "- Never use fillers like 'البته' or 'حتماً کمک می‌کنم'.\n\n"
                f"[Personality: {persona}]"
            )

            incoming = (event.raw_text or "").strip()

            # ── Media branch: photo / sticker / GIF / video
            media_msg = None
            media_kind = None
            try:
                from telethon.tl.types import DocumentAttributeAnimated, DocumentAttributeSticker, DocumentAttributeVideo
                def _kind(m):
                    if m is None:
                        return None
                    if getattr(m, "photo", None):
                        return "photo"
                    if getattr(m, "sticker", None):
                        return "sticker"
                    if getattr(m, "video", None):
                        return "video"
                    if getattr(m, "video_note", None):
                        return "video_note"
                    _doc = getattr(m, "document", None)
                    if _doc is not None:
                        _m = (getattr(_doc, "mime_type", "") or "").lower()
                        _attrs = getattr(_doc, "attributes", []) or []
                        for _a in _attrs:
                            if isinstance(_a, DocumentAttributeSticker):
                                return "sticker"
                            if isinstance(_a, DocumentAttributeAnimated):
                                return "gif"
                            if isinstance(_a, DocumentAttributeVideo):
                                return "video"
                        if _m == "image/webp":
                            return "sticker"
                        if _m == "image/gif":
                            return "gif"
                        if _m.startswith("video/"):
                            return "video"
                    return None
                _k = _kind(event.message)
                if _k:
                    media_msg, media_kind = event.message, _k
                elif getattr(event.message, "reply_to_msg_id", None):
                    _rep = await event.get_reply_message()
                    _k2 = _kind(_rep)
                    if _k2:
                        media_msg, media_kind = _rep, _k2
            except Exception:
                pass

            if media_msg is not None:
                # Use file=bytes (more reliable than BytesIO in Telethon across versions)
                try:
                    _img = await media_msg.download_media(file=bytes)
                except Exception as _de:
                    log.warning(f"[SEC-VISION] download_media(bytes) failed: {_de}")
                    _img = None
                if not _img:
                    # Retry with BytesIO
                    try:
                        import io as _io
                        _bio = _io.BytesIO()
                        await media_msg.download_media(file=_bio)
                        _img = _bio.getvalue()
                    except Exception as _de2:
                        log.warning(f"[SEC-VISION] download_media(BytesIO) failed: {_de2}")
                        _img = None
                if not _img:
                    log.warning(f"[SEC-VISION] could not download media kind={media_kind}")
                    try:
                        await event.reply("(نتونستم این فایل رو دانلود کنم، دوباره بفرستش)")
                    except Exception:
                        pass
                    return True

                log.info(f"[SEC-VISION] kind={media_kind} bytes={len(_img)}")

                # Determine MIME
                _mime = "image/jpeg"
                _doc = getattr(media_msg, "document", None)
                _mm = (getattr(_doc, "mime_type", "") or "").lower() if _doc else ""
                if media_kind == "sticker":
                    if _mm == "application/x-tgsticker" or _mm.endswith(".tgs"):
                        try:
                            await event.reply("(این استیکر متحرکه و قابل خوندن نیست، یک عکس یا گیف بفرست)")
                        except Exception:
                            pass
                        return True
                    _mime = _mm or "image/webp"
                elif media_kind == "gif":
                    _mime = "image/gif" if _mm == "image/gif" else "video/mp4"
                elif media_kind in ("video", "video_note"):
                    _mime = "video/mp4"
                elif media_kind == "photo":
                    _mime = "image/jpeg"

                _label = {"photo": "عکس", "sticker": "استیکر", "gif": "گیف", "video": "ویدیو", "video_note": "ویدیو نوت"}.get(media_kind, "مدیا")
                _q = incoming or f"این {_label} رو ببین و واکنش طبیعی بده."
                _vision_prompt = (
                    f"[کاربر این {_label} رو فرستاد]\n"
                    f"سؤال/پیام: {_q}\n\n"
                    f"با همان لحن شخصیت بالا واکنش طبیعی بده (۲ تا ۴ جمله). "
                    f"اگر سؤالی داخلش هست جواب بده. اگر توصیف می‌خواهد توضیح بده. "
                    f"اگر خنده‌دار/بامزه بود واکنش بامزه بده. هرگز نگو که صاحب اکانت آفلاین است یا بعداً جواب می‌دهد."
                )
                reply = None
                try:
                    reply = await _jai.get_gemini_vision(_img, _mime, _vision_prompt, system)
                except Exception as _ve:
                    log.warning(f"[SEC-VISION] gemini error: {_ve}")
                if not reply:
                    try:
                        reply = await _jai.get_openai_vision(_img, _mime, _vision_prompt, system)
                    except Exception as _ve2:
                        log.warning(f"[SEC-VISION] openai error: {_ve2}")
                if not reply:
                    # Fallback: AI text-only reaction mentioning media kind
                    try:
                        _fb = await _jai.get_ai_response(
                            f"کاربر یک {_label} فرستاد. با لحن شخصیت بالا یک واکنش طبیعی و کوتاه بده.",
                            system=system,
                        )
                        reply = _fb if _fb and not _fb.startswith("❌") else None
                    except Exception:
                        reply = None
                if not reply:
                    try:
                        await event.reply(f"(این {_label} رو دیدم ولی نتونستم تحلیلش کنم — دوباره بفرست یا توضیح بده چی هست)")
                    except Exception:
                        pass
                    return True
                reply = reply.strip()
                if len(reply) > 2000:
                    reply = reply[:2000] + "..."
                try:
                    _jai._memory_append(mem_key, "user", f"[{_label}] {_q[:300]}")
                    _jai._memory_append(mem_key, "assistant", reply)
                except Exception:
                    pass
                try:
                    await event.reply(reply)
                    return True
                except Exception as _e:
                    log.warning(f"smart secretary media reply failed: {_e}")
                    return False

            if not incoming:
                return False

            # ── Web search (same as main .جیزس)
            web_text = ""
            try:
                if _jai._needs_web(incoming):
                    web_text = await _jai._web_search(incoming)
            except Exception as _we:
                log.warning(f"[SEC-WEB] {_we}")

            # ── Date/time ground truth
            try:
                import datetime as _dt, pytz as _tz
                _now = _dt.datetime.now(_tz.timezone("Asia/Tehran"))
                from persiantools.jdatetime import JalaliDate
                _jdate = JalaliDate(_now).strftime("%Y/%m/%d")
                _day = _jai._persian_day(_now) if hasattr(_jai, "_persian_day") else _now.strftime("%A")
                date_prefix = (
                    f"[تاریخ: {_day} — {_jdate} شمسی، {_now.strftime('%Y/%m/%d')} میلادی، "
                    f"ساعت {_now.strftime('%H:%M')} تهران]\n\n"
                )
            except Exception:
                date_prefix = ""

            # ── Memory (conversation with THIS sender in THIS chat)
            memory_text = ""
            if mem:
                _lines = ["[گفتگوی قبلی با این شخص — اگر مرتبط بود استفاده کن، کلمه‌به‌کلمه تکرار نکن]"]
                for m in mem[-12:]:
                    _role = "طرف" if m["role"] == "user" else "تو"
                    _lines.append(f"{_role}: {m['content']}")
                memory_text = "\n".join(_lines) + "\n\n"

            full_prompt = (
                f"{date_prefix}{memory_text}"
                f"پیام ورودی از طرف مقابل:\n{incoming}\n"
            )
            if web_text:
                full_prompt += f"\n[نتایج زنده از وب — منبع حقیقت]:\n{web_text}\n"
            full_prompt += (
                "\n[با همان لحن شخصیت بالا جواب بده — ۲ تا ۵ جمله، خودمونی و طبیعی، "
                "نه رباتی نه تک‌کلمه‌ای. اگر سؤال واقعی بود از داده وب استفاده کن. "
                "اگر منبع لینک داشت، به‌صورت [دامنه](url) بده.]"
            )

            reply = None
            try:
                reply = await _jai.get_ai_response(full_prompt, system=system)
            except Exception as _ae:
                log.warning(f"[SEC-AI] {_ae}")
                reply = None
            if not reply or reply.startswith("❌"):
                return False
            reply = reply.strip()
            if len(reply) > 2000:
                reply = reply[:2000] + "..."

            try:
                _jai._memory_append(mem_key, "user", incoming)
                _jai._memory_append(mem_key, "assistant", reply)
            except Exception:
                pass

            try:
                await event.reply(reply)
                return True
            except Exception as e:
                log.warning(f"smart secretary reply failed: {e}")
                return False
        except Exception as e:
            log.warning(f"smart secretary pipeline error: {e}")
            return False

    # Track when the owner last sent an OUTGOING message so `_is_owner_recently_online`
    # can gate the smart secretary. Updated on every outgoing private message.
    @client.on(events.NewMessage(outgoing=True))
    async def _track_owner_activity(event: events.NewMessage.Event) -> None:
        try:
            uid = await _own_id()
            if uid:
                _OWNER_LAST_OUTGOING[uid] = time.time()
        except Exception:
            pass

    @client.on(events.NewMessage(incoming=True))
    async def on_incoming(event: events.NewMessage.Event) -> None:
        uid = await _own_id()
        if not uid:
            return
        sender = event.sender_id
        if not sender or sender == uid:
            return
        try:
            from bot.database import is_muted, get_setting, get_secretary_smart
            if event.is_private and await is_muted(uid, sender):
                try:
                    await event.delete()
                except Exception:
                    pass
                return
            if event.is_private and await get_setting(uid, "lock_pv", 0):
                try:
                    await event.delete()
                except Exception:
                    pass
                return
            if event.is_private:
                # Ignore bots in private — only respond to real users.
                try:
                    _snd = await event.get_sender()
                except Exception:
                    _snd = None
                if _snd is not None and getattr(_snd, "bot", False):
                    return
                # Priority: smart secretary (AI) → plain secretary (fixed text)
                smart_on = False
                try:
                    smart_on = await get_secretary_smart(uid)
                except Exception:
                    smart_on = False
                if smart_on:
                    if await _reply_smart_private(client, uid, event):
                        return
                if await get_setting(uid, "secretary_on", 0):
                    txt = await get_setting(uid, "secretary_text")
                    if txt:
                        try:
                            await event.reply(txt)
                        except Exception:
                            pass
        except Exception as e:
            log.warning(f"incoming enforcement failed: {e}")
