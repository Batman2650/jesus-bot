"""Tabchi plugin: repeatedly send a user-provided message/banner to one or more targets.

Commands (prefix from config):
- .تبچی روشن              → turn on
- .تبچی خاموش             → turn off
- .تنظیم تبچی <text>      → set the text to send
- .تنظیم زمان تبچی <m:ss> → set interval (minutes:seconds)
- .تنظیم تبچی در این چت   → add the current chat to the target list
- .تنظیم مقصد تمام چت ها  → target = all groups/channels (legacy mode)
- .لیست مقصدها            → show coded target list
- .حذف مقصد <code|id>     → remove a target by its code (or chat id)
- .حذف همه مقصدها         → clear the whole target list
- .تنظیم بنر              → reply to a photo/file/message → save as banner
- .حذف بنر                → delete banner

Data is stored in Neon per user. Loop is resilient to disconnects.
"""
import asyncio
import base64
import io
import logging
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.tabchi")
SIG = "✍️ Jesus Self | تبچی"

_RUNNING = {}


def _sniff_image_ext(data: bytes):
    """Return (extension, mime) if data is a supported image, else (None, None).
    Telegram accepts JPEG/PNG as inline photos; WEBP is supported too."""
    if not data:
        return None, None
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None, None


async def _send_payload(client, peer, text, banner):
    """Send text-only OR re-send the saved banner message + caption.

    The banner is not stored in the DB — only a (msg_id, msg_chat) pointer
    to a Saved-Messages message that holds the original photo/file. We fetch
    that message and forward it, so no bytes live in Neon.
    """
    caption = text or (banner.get('text') if banner else None) or ""
    # Telegram limits photo captions to 1024 chars and document captions to 4096.
    if caption and len(caption) > 1024:
        caption = caption[:1021] + "..."

    if banner and banner.get('msg_id'):
        _mid = banner['msg_id']
        _mchat = banner.get('msg_chat')
        try:
            ref_msg = await client.get_messages(_mchat or "me", ids=_mid)
        except Exception as e:
            log.warning(f"[tabchi] banner fetch failed: {type(e).__name__}: {e}")
            ref_msg = None
        if ref_msg is None:
            # Banner message was deleted from Saved Messages by the user.
            log.warning(f"[tabchi] banner message {_mid} is gone (deleted from Saved Messages)")
            # Notify the owner so they can re-set it.
            try:
                me = await client.get_me()
                await client.send_message(
                    me.id,
                    "⚠️ <b>بنر تبچی پیدا نشد</b>\n\n"
                    "پیامی که به‌عنوان بنر در Saved Messages ذخیره شده بود پاک شده است. "
                    "لطفاً دوباره روی عکس موردنظر ریپلای کن و <code>.تنظیم بنر</code> بزن.",
                    parse_mode="html",
                )
            except Exception:
                pass
            # Fall back to caption-only so at least something is delivered.
            if caption:
                await client.send_message(peer, caption)
                return True
            return False
        # Re-send using the referenced message's media. `.copy()` preserves
        # photo/document/attributes without any base64 in our DB.
        try:
            await client.send_message(
                peer,
                ref_msg.media,
                caption=caption,
                parse_mode="html",
            )
            return True
        except Exception as e:
            log.warning(f"[tabchi] banner re-send failed: {type(e).__name__}: {e}")
            # Fallback: forward the message then edit the caption.
            try:
                fwd = await client.forward_messages(peer, ref_msg.id, from_peer=_mchat or "me")
                if caption and fwd is not None:
                    try:
                        await fwd.edit(caption, parse_mode="html")
                    except Exception:
                        pass
                return True
            except Exception as e2:
                log.warning(f"[tabchi] banner forward failed: {type(e2).__name__}: {e2}")

    if caption:
        await client.send_message(peer, caption)
        return True
    return False


async def _loop(client, me_id):
    from bot.database import (
        get_tabchi_active, get_tabchi_text, get_tabchi_interval, get_tabchi_target,
        get_tabchi_banner, get_tabchi_targets,
    )
    loop = asyncio.get_event_loop()
    next_send = None  # monotonic deadline for the NEXT full cycle
    last_cooldown = None  # detect interval change from the user
    while True:
        try:
            try:
                from bot.anti_rip import is_quiet as _is_q
                if _is_q(me_id):
                    await asyncio.sleep(15)
                    continue
            except Exception:
                pass
            if not client.is_connected():
                await asyncio.sleep(2)
                next_send = None
                continue
            try:
                active = await get_tabchi_active(me_id)
            except Exception as e:
                log.debug(f"[tabchi] DB active read: {e}")
                active = False
            if not active:
                next_send = None
                last_cooldown = None
                await asyncio.sleep(2)
                continue

            try:
                text = await get_tabchi_text(me_id)
                interval_str = await get_tabchi_interval(me_id)
                legacy_target = await get_tabchi_target(me_id)
                banner = await get_tabchi_banner(me_id)
                targets = await get_tabchi_targets(me_id)
            except Exception as e:
                log.debug(f"[tabchi] DB settings read: {e}")
                await asyncio.sleep(5)
                continue

            if not interval_str:
                next_send = None
                last_cooldown = None
                await asyncio.sleep(3)
                continue
            if not text and not banner:
                next_send = None
                last_cooldown = None
                await asyncio.sleep(3)
                continue

            try:
                parts = interval_str.strip().split(":")
                cooldown = int(parts[0]) * 60 + int(parts[1])
                # Respect the user's interval EXACTLY (no forced minimum).
                # Only guard against 0/negative to prevent a tight loop.
                if cooldown <= 0:
                    cooldown = 1
            except Exception:
                cooldown = 60

            # If the user changed the interval, drop the old schedule and
            # reschedule from NOW so the new value takes effect immediately.
            if last_cooldown is not None and cooldown != last_cooldown:
                log.info(f"[tabchi] interval changed {last_cooldown}s -> {cooldown}s, rescheduling")
                next_send = loop.time()
            last_cooldown = cooldown

            # Sleep in short slices so a fresh interval change / off-switch is
            # picked up quickly instead of waiting out the whole old deadline.
            now = loop.time()
            if next_send is None:
                next_send = now  # first fire immediately
            while next_send > loop.time():
                remaining = next_send - loop.time()
                await asyncio.sleep(min(1.0, remaining))
                # Re-check active + interval while waiting so the user's latest
                # setting is honored the instant it changes.
                try:
                    if not await get_tabchi_active(me_id):
                        next_send = None
                        last_cooldown = None
                        break
                    _iv = await get_tabchi_interval(me_id)
                    if _iv and _iv != interval_str:
                        log.info("[tabchi] interval changed during wait, rescheduling")
                        next_send = loop.time()
                        break
                except Exception:
                    pass
            if next_send is None:
                continue
            cycle_start = loop.time()
            # ── DB-level dedup guard: if the last persisted send happened
            # less than `cooldown` seconds ago, we are a DUPLICATE loop or a
            # fresh restart. Skip this cycle entirely instead of sending early.
            try:
                from bot.database import get_tabchi_last_send as _gls
                _last = float(await _gls(me_id) or 0.0)
                _now_wall = __import__('time').time()
                if _last > 0 and (_now_wall - _last) < (cooldown - 1):
                    _wait = cooldown - (_now_wall - _last)
                    log.info(f"[tabchi] dedup: last send was {_now_wall - _last:.1f}s ago, waiting {_wait:.1f}s")
                    next_send = loop.time() + max(1.0, _wait)
                    # skip this cycle
                    continue
            except Exception as _ge:
                log.debug(f"[tabchi] last_send read failed: {_ge}")
            # ── Schedule next cycle AFTER this one completes, so total period
            # is (send duration + cooldown). This guarantees we NEVER fire
            # faster than the user's configured interval, even if sends are slow.
            next_send = loop.time() + cooldown

            # Build the list of resolved target ids
            resolved = []
            if targets:
                for t in targets:
                    try:
                        resolved.append(int(t['id']))
                    except (KeyError, TypeError, ValueError):
                        continue
            elif legacy_target and legacy_target != "all":
                try:
                    resolved.append(int(legacy_target))
                except (TypeError, ValueError):
                    pass

            # Priority: coded targets list > legacy single target > legacy broadcast.
            if resolved:
                for cid in resolved:
                    try:
                        await _send_payload(client, cid, text, banner)
                        log.info(f"[tabchi] sent to {cid}")
                    except Exception as e:
                        log.debug(f"[tabchi] send to {cid}: {type(e).__name__} {e}")
                    await asyncio.sleep(0.8)
            elif legacy_target == "all":
                sent_count = 0
                try:
                    async for dialog in client.iter_dialogs(limit=50):
                        if not (dialog.is_group or dialog.is_channel):
                            continue
                        try:
                            ok = await _send_payload(client, dialog.id, text, banner)
                            if ok:
                                sent_count += 1
                        except Exception as e:
                            log.debug(f"[tabchi] send {dialog.id}: {e}")
                        await asyncio.sleep(1)
                    log.info(f"[tabchi] sent to {sent_count} chats")
                except Exception as e:
                    log.debug(f"[tabchi] broadcast: {e}")
            else:
                next_send = None
                await asyncio.sleep(5)
                continue

            # Persist the completion timestamp so a second loop (or a fresh
            # restart) can detect "already sent recently" and skip instead of
            # firing early.
            try:
                from bot.database import set_tabchi_last_send as _sls
                import time as _t
                await _sls(me_id, _t.time())
            except Exception as _se:
                log.debug(f"[tabchi] last_send write failed: {_se}")
            # If sending took longer than cooldown, do not wait extra; simply
            # let the next iteration fire immediately (no drift, no double-sleep).
            log.info(f"[tabchi] cycle done in {loop.time() - cycle_start:.1f}s (interval {cooldown}s)")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"[tabchi] loop: {e}")
            await asyncio.sleep(30)


async def _bootstrap(client):
    for _ in range(90):
        try:
            if client.is_connected():
                break
        except Exception:
            pass
        await asyncio.sleep(1)
    try:
        me = await client.get_me()
    except Exception as e:
        log.warning(f"tabchi bootstrap: {e}")
        return
    # ── CRITICAL: key by user_id, NOT id(client) ──
    # id(client) changes on every reconnect and can be reused by Python.
    # That caused duplicate loops (messages faster than the user's interval).
    key = int(me.id)
    # Cancel EVERY previous task registered for this user (belt + suspenders).
    old_tasks = _RUNNING.pop(key, None)
    if isinstance(old_tasks, list):
        for t in old_tasks:
            if t and not t.done():
                try:
                    t.cancel()
                except Exception:
                    pass
    elif old_tasks and not old_tasks.done():
        try:
            old_tasks.cancel()
        except Exception:
            pass
    # NOTE: never cancel OTHER users' tabchi loops here. This bootstrap runs
    # once per client start, so a global sweep was killing every other user's
    # tabchi task whenever a new selfbot connected on the same host.
    task = asyncio.create_task(_loop(client, key))
    _RUNNING[key] = task
    log.info(f"tabchi started for uid={me.id} (task keyed by uid)")


_MAX_BANNER_BYTES = 5 * 1024 * 1024  # 5 MB cap


def _fmt_targets_list(targets):
    if not targets:
        return "📭 <b>هیچ مقصدی ثبت نشده است.</b>\n\n" + (
            "برای افزودن: داخل گروه/کانال برو و <code>.تنظیم تبچی در این چت</code> را بزن."
        )
    lines = ["📋 <b>لیست مقصدهای ثبت‌شده:</b>\n"]
    for i, t in enumerate(targets, 1):
        code = str(t.get('code', '?')).upper()
        title = t.get('title', 'بدون نام')
        cid = t.get('id', '?')
        lines.append(f"{i}. <b>{title}</b>\n   کد: <code>{code}</code> — ID: <code>{cid}</code>")
    lines.append("")
    lines.append("🗑 <b>حذف:</b> <code>.حذف مقصد CODE</code>")
    lines.append("🧹 <b>حذف همه:</b> <code>.حذف همه مقصدها</code>")
    return "\n".join(lines)


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)
    _me = {"id": None}

    async def _uid():
        if _me["id"] is None:
            try:
                if not client.is_connected():
                    return None
                me = await client.get_me()
                _me["id"] = me.id
            except Exception:
                pass
        return _me["id"]

    @client.on(events.NewMessage(
        outgoing=True,
        pattern=rf"^{_ep}(?:تبچی|تنظیم تبچی|تنظیم زمان تبچی|تنظیم مقصد|تنظیم بنر|حذف بنر|حذف مقصد|حذف همه مقصدها|لیست مقصدها).*",
    ))
    async def tabchi_cmd(event: events.NewMessage.Event) -> None:
        uid = await _uid()
        if not uid:
            return
        raw = (event.raw_text or "").strip()
        from bot.database import (
            set_tabchi_active, set_tabchi_text, set_tabchi_interval,
            set_tabchi_target, get_tabchi_text, get_tabchi_interval, get_tabchi_target,
            set_tabchi_banner_ref, clear_tabchi_banner, get_tabchi_banner,
            get_tabchi_targets, add_tabchi_target, remove_tabchi_target, clear_tabchi_targets,
        )

        try:
            # ---------- .لیست مقصدها ----------
            if raw == f"{p}لیست مقصدها":
                targets = await get_tabchi_targets(uid)
                await event.edit(_fmt_targets_list(targets) + f"\n\n{SIG}", parse_mode="html")
                return

            # ---------- .حذف همه مقصدها ----------
            if raw == f"{p}حذف همه مقصدها":
                await clear_tabchi_targets(uid)
                await event.edit(f"🧹 <b>همهٔ مقصدها حذف شدند.</b>\n\n{SIG}", parse_mode="html")
                return

            # ---------- .حذف مقصد <code|id> ----------
            if raw.startswith(f"{p}حذف مقصد "):
                key = raw[len(f"{p}حذف مقصد "):].strip()
                if not key:
                    await event.edit(f"⚠️ کد مقصد را وارد کن. مثال: <code>{p}حذف مقصد AB12CD</code>", parse_mode="html")
                    return
                removed = await remove_tabchi_target(uid, key)
                if removed:
                    await event.edit(
                        f"🗑 <b>مقصد حذف شد:</b> {removed.get('title', '')}\n"
                        f"کد: <code>{str(removed.get('code','')).upper()}</code>\n\n{SIG}",
                        parse_mode="html",
                    )
                else:
                    await event.edit(
                        f"❌ مقصدی با کد/شناسهٔ <code>{key}</code> پیدا نشد.\n"
                        f"برای دیدن لیست: <code>{p}لیست مقصدها</code>",
                        parse_mode="html",
                    )
                return

            # ---------- .تنظیم بنر (reply to a media/text) ----------
            if raw == f"{p}تنظیم بنر":
                reply = await event.get_reply_message()
                if not reply:
                    await event.edit(
                        f"⚠️ روی یک عکس/فایل/پیام ریپلای کن و بنویس <code>{p}تنظیم بنر</code>.",
                        parse_mode="html",
                    )
                    return
                banner_text = (reply.raw_text or "").strip() or None
                media = getattr(reply, "media", None) or getattr(reply, "document", None) or getattr(reply, "photo", None)
                if media is None:
                    if not banner_text:
                        await event.edit("⚠️ پیام ریپلای‌شده نه متن دارد و نه مدیا.", parse_mode="html")
                        return
                    await set_tabchi_banner_ref(uid, None, None, None, None, banner_text)
                    prev = banner_text if len(banner_text) <= 60 else banner_text[:60] + "..."
                    await event.edit(
                        f"✅ <b>بنر متنی ثبت شد:</b>\n<blockquote>{prev}</blockquote>\n\n{SIG}",
                        parse_mode="html",
                    )
                    return

                # ── Save the banner as a MESSAGE REFERENCE in Saved Messages ──
                # No base64, no Neon bloat, no memory strain. We forward the
                # replied media to Saved Messages and store ONLY its msg_id.
                await event.edit("📌 در حال ذخیره بنر در Saved Messages...")
                is_photo = getattr(reply, "photo", None) is not None
                kind = "photo" if is_photo else "file"
                name = None
                try:
                    doc = getattr(reply, "document", None) or getattr(reply, "media", None)
                    attrs = getattr(getattr(doc, "document", doc), "attributes", None) or getattr(doc, "attributes", None)
                    if attrs:
                        for a in attrs:
                            fn = getattr(a, "file_name", None)
                            if fn:
                                name = fn
                                break
                except Exception:
                    pass
                try:
                    saved = await client.send_message(
                        "me", reply.media,
                        caption="🖼 بنر تبچی — این پیام را حذف نکن!",
                        parse_mode="html",
                    )
                except Exception as e:
                    # Fallback: forward instead of copy
                    try:
                        saved = await client.forward_messages("me", reply.id, from_peer=event.chat_id)
                    except Exception as e2:
                        await event.edit(f"❌ ذخیره بنر ناموفق: <code>{e} / {e2}</code>", parse_mode="html")
                        return
                if saved is None:
                    await event.edit("❌ ذخیره بنر ناموفق (پیام خالی برگشت).", parse_mode="html")
                    return
                await set_tabchi_banner_ref(uid, saved.id, "me", kind, name, banner_text)
                label = "عکس" if is_photo else "فایل"
                cap = f" + متن: {banner_text[:40]}..." if banner_text else ""
                await event.edit(
                    f"✅ <b>بنر ثبت شد</b> ({label}{cap})\n\n"
                    "<blockquote>📌 تصویر در <b>Saved Messages</b> شما ذخیره شد. "
                    "این پیام را <b>حذف نکنید</b> — اگر پاک شود، بنر دیگر ارسال نمی‌شود." 
                    "اگر پاک کردید، دوباره روی عکس ریپلای کنید و <code>.تنظیم بنر</code> بزنید.</blockquote>"
                    f"\n\n{SIG}",
                    parse_mode="html",
                )
                return

            if raw == f"{p}حذف بنر":
                await clear_tabchi_banner(uid)
                await event.edit(f"🗑 <b>بنر حذف شد.</b>\n\n{SIG}", parse_mode="html")
                return

            # ---------- on/off ----------
            if raw == f"{p}تبچی روشن":
                txt = await get_tabchi_text(uid)
                iv = await get_tabchi_interval(uid)
                tg = await get_tabchi_target(uid)
                targets = await get_tabchi_targets(uid)
                bn = await get_tabchi_banner(uid)
                if not txt and not bn:
                    await event.edit(
                        f"⚠️ ابتدا متن یا بنر را تنظیم کن:\n"
                        f"<code>{p}تنظیم تبچی &lt;متن&gt;</code>\n"
                        f"یا روی یک عکس/فایل ریپلای کن و بزن <code>{p}تنظیم بنر</code>",
                        parse_mode="html",
                    )
                    return
                if not iv:
                    await event.edit(f"⚠️ ابتدا زمان را تنظیم کن: <code>{p}تنظیم زمان تبچی 5:0</code>", parse_mode="html")
                    return
                if not targets and not tg:
                    await event.edit(
                        f"⚠️ ابتدا مقصد را تنظیم کن: داخل چت بزن <code>{p}تنظیم تبچی در این چت</code> "
                        f"یا <code>{p}تنظیم مقصد تمام چت ها</code>",
                        parse_mode="html",
                    )
                    return
                await set_tabchi_active(uid, True)
                cnt = len(targets) if targets else 1
                await event.edit(
                    f"✅ <b>تبچی روشن شد.</b>\n"
                    f"🎯 تعداد مقصدهای فعال: <b>{cnt}</b>\n\n{SIG}",
                    parse_mode="html",
                )
                return

            if raw == f"{p}تبچی خاموش":
                await set_tabchi_active(uid, False)
                await event.edit(f"🔴 <b>تبچی خاموش شد.</b>\n\n{SIG}", parse_mode="html")
                return

            # ---------- target ----------
            if raw == f"{p}تنظیم تبچی در این چت":
                if not event.is_group and not event.is_channel:
                    await event.edit("⚠️ این چت گروه/کانال نیست. این دستور را داخل گروه بزن.", parse_mode="html")
                    return
                try:
                    chat = await event.get_chat()
                    title = getattr(chat, "title", None) or getattr(chat, "username", None) or "چت"
                except Exception:
                    title = "چت"
                t = await add_tabchi_target(uid, str(event.chat_id), title)
                # Also keep legacy target in sync so single-target logic doesn't break
                await set_tabchi_target(uid, str(event.chat_id), title)
                await event.edit(
                    f"✅ <b>مقصد اضافه شد:</b> {title}\n"
                    f"🔑 کد مقصد: <code>{t['code']}</code>\n\n"
                    f"برای دیدن لیست: <code>{p}لیست مقصدها</code>\n\n{SIG}",
                    parse_mode="html",
                )
                return

            if raw == f"{p}تنظیم مقصد تمام چت ها":
                await set_tabchi_target(uid, "all", "تمام چت ها")
                await event.edit(f"✅ <b>مقصد تبچی:</b> تمام گروه‌ها و کانال‌ها\n\n{SIG}", parse_mode="html")
                return

            # ---------- interval ----------
            if raw.startswith(f"{p}تنظیم زمان تبچی "):
                iv = raw[len(f"{p}تنظیم زمان تبچی "):].strip()
                if not _re.fullmatch(r"\d+:\d{1,2}", iv):
                    await event.edit(
                        f"⚠️ فرمت زمان اشتباه است. مثال: <code>{p}تنظیم زمان تبچی 5:0</code> (دقیقه:ثانیه)",
                        parse_mode="html",
                    )
                    return
                await set_tabchi_interval(uid, iv)
                await event.edit(f"✅ <b>زمان تبچی:</b> هر {iv} (دقیقه:ثانیه)\n\n{SIG}", parse_mode="html")
                return

            # ---------- text ----------
            if raw.startswith(f"{p}تنظیم تبچی "):
                new_text = raw[len(f"{p}تنظیم تبچی "):].strip()
                if not new_text:
                    return
                if len(new_text) > 2000:
                    await event.edit("⚠️ متن خیلی طولانی است.", parse_mode="html")
                    return
                await set_tabchi_text(uid, new_text)
                preview = new_text if len(new_text) <= 60 else new_text[:60] + "..."
                await event.edit(
                    f"✅ <b>متن تبچی تنظیم شد:</b>\n<blockquote>{preview}</blockquote>\n\n{SIG}",
                    parse_mode="html",
                )
                return

            # ---------- help ----------
            await event.edit(
                f"✍️ <b>تبچی</b>\n\n"
                f"<code>{p}تبچی روشن</code> — شروع\n"
                f"<code>{p}تبچی خاموش</code> — توقف\n"
                f"<code>{p}تنظیم تبچی [متن]</code> — تعیین متن\n"
                f"<code>{p}تنظیم بنر</code> — (ریپلای) ثبت عکس/فایل/متن به‌عنوان بنر\n"
                f"<code>{p}حذف بنر</code> — حذف بنر\n"
                f"<code>{p}تنظیم زمان تبچی 5:0</code> — تعیین زمان\n"
                f"<code>{p}تنظیم تبچی در این چت</code> — افزودن این چت به مقصدها\n"
                f"<code>{p}تنظیم مقصد تمام چت ها</code> — مقصد: همه جا\n"
                f"<code>{p}لیست مقصدها</code> — نمایش لیست مقصدها با کد\n"
                f"<code>{p}حذف مقصد CODE</code> — حذف یک مقصد با کد\n"
                f"<code>{p}حذف همه مقصدها</code> — پاک کردن کل لیست\n\n{SIG}",
                parse_mode="html",
            )
        except Exception as e:
            try:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass

    asyncio.create_task(_bootstrap(client))
