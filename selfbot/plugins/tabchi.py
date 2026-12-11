"""Tabchi plugin: repeatedly send a user-provided message/banner to a chat or all chats.

Commands (prefix from config):
- .تبچی روشن              → turn on
- .تبچی خاموش             → turn off
- .تنظیم تبچی <text>      → set the text to send
- .تنظیم زمان تبچی <m:ss> → set interval (minutes:seconds)
- .تنظیم تبچی در این چت   → target = current chat
- .تنظیم مقصد تمام چت ها  → target = all groups/channels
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


def _decode_banner(banner):
    try:
        return io.BytesIO(base64.b64decode(banner['b64']))
    except Exception as e:
        log.debug(f"[tabchi] banner decode: {e}")
        return None


async def _send_payload(client, peer, text, banner):
    """Send either plain text or a banner (photo/file) with optional caption."""
    caption = text or (banner.get('text') if banner else None) or ""
    if banner and banner.get('b64'):
        bio = _decode_banner(banner)
        if bio is not None:
            kind = banner.get('kind') or 'photo'
            try:
                if kind == 'photo':
                    await client.send_message(peer, file=bio, message=caption, force_document=False)
                else:
                    await client.send_message(peer, file=bio, message=caption, force_document=True,
                                             attributes=[])
                return True
            except Exception as e:
                log.debug(f"[tabchi] banner send failed ({kind}): {e}")
    if caption:
        await client.send_message(peer, caption)
        return True
    return False


async def _loop(client, me_id):
    from bot.database import (
        get_tabchi_active, get_tabchi_text, get_tabchi_interval, get_tabchi_target,
        get_tabchi_banner,
    )
    while True:
        try:
            if not client.is_connected():
                await asyncio.sleep(5)
                continue
            try:
                active = await get_tabchi_active(me_id)
            except Exception as e:
                log.debug(f"[tabchi] DB active read: {e}")
                active = False
            if not active:
                await asyncio.sleep(4)
                continue

            try:
                text = await get_tabchi_text(me_id)
                interval_str = await get_tabchi_interval(me_id)
                target = await get_tabchi_target(me_id)
                banner = await get_tabchi_banner(me_id)
            except Exception as e:
                log.debug(f"[tabchi] DB settings read: {e}")
                await asyncio.sleep(10)
                continue

            # Validate: need target + interval + (text OR banner)
            if not interval_str or not target:
                await asyncio.sleep(5)
                continue
            if not text and not banner:
                await asyncio.sleep(5)
                continue

            try:
                parts = interval_str.strip().split(":")
                cooldown = int(parts[0]) * 60 + int(parts[1])
                if cooldown < 20:
                    cooldown = 20
            except Exception:
                cooldown = 60

            if target == "all":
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
                try:
                    peer = int(target)
                    await _send_payload(client, peer, text, banner)
                    log.info(f"[tabchi] sent to {target}")
                except Exception as e:
                    log.debug(f"[tabchi] send to {target}: {type(e).__name__} {e}")

            await asyncio.sleep(cooldown)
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
    old = _RUNNING.pop(id(client), None)
    if old and not old.done():
        old.cancel()
    _RUNNING[id(client)] = asyncio.create_task(_loop(client, me.id))
    log.info(f"tabchi started for uid={me.id}")


_MAX_BANNER_BYTES = 5 * 1024 * 1024  # 5 MB cap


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
        pattern=rf"^{_ep}(?:تبچی|تنظیم تبچی|تنظیم زمان تبچی|تنظیم مقصد|تنظیم بنر|حذف بنر).*",
    ))
    async def tabchi_cmd(event: events.NewMessage.Event) -> None:
        uid = await _uid()
        if not uid:
            return
        raw = (event.raw_text or "").strip()
        from bot.database import (
            set_tabchi_active, set_tabchi_text, set_tabchi_interval,
            set_tabchi_target, get_tabchi_text, get_tabchi_interval, get_tabchi_target,
            set_tabchi_banner, clear_tabchi_banner, get_tabchi_banner,
        )

        try:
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
                    # text-only banner
                    if not banner_text:
                        await event.edit("⚠️ پیام ریپلای‌شده نه متن دارد و نه مدیا.", parse_mode="html")
                        return
                    await set_tabchi_banner(uid, None, None, None, banner_text)
                    prev = banner_text if len(banner_text) <= 60 else banner_text[:60] + "..."
                    await event.edit(
                        f"✅ <b>بنر متنی ثبت شد:</b>\n<blockquote>{prev}</blockquote>\n\n{SIG}",
                        parse_mode="html",
                    )
                    return

                await event.edit("⬇️ در حال دانلود بنر...")
                try:
                    data = await client.download_media(reply, file=bytes)
                except Exception as e:
                    await event.edit(f"❌ دانلود بنر ناموفق: <code>{e}</code>", parse_mode="html")
                    return
                if not data:
                    await event.edit("❌ مدیای ریپلای‌شده قابل دانلود نبود.", parse_mode="html")
                    return
                if len(data) > _MAX_BANNER_BYTES:
                    await event.edit("❌ حجم بنر بیش از ۵ مگابایت است.", parse_mode="html")
                    return
                b64 = base64.b64encode(data).decode("ascii")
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
                await set_tabchi_banner(uid, b64, kind, name, banner_text)
                label = "عکس" if is_photo else "فایل"
                cap = f" + متن: {banner_text[:40]}..." if banner_text else ""
                await event.edit(
                    f"✅ <b>بنر ثبت شد</b> ({label}{cap})\n\n{SIG}", parse_mode="html",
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
                if not tg:
                    await event.edit(
                        f"⚠️ ابتدا مقصد را تنظیم کن: <code>{p}تنظیم تبچی در این چت</code> یا "
                        f"<code>{p}تنظیم مقصد تمام چت ها</code>",
                        parse_mode="html",
                    )
                    return
                await set_tabchi_active(uid, True)
                await event.edit(f"✅ <b>تبچی روشن شد.</b>\n\n{SIG}", parse_mode="html")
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
                await set_tabchi_target(uid, str(event.chat_id), title)
                await event.edit(f"✅ <b>مقصد تبچی:</b> همین چت ({title})\n\n{SIG}", parse_mode="html")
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
                f"<code>{p}تنظیم تبچی در این چت</code> — مقصد: همین چت\n"
                f"<code>{p}تنظیم مقصد تمام چت ها</code> — مقصد: همه جا\n\n{SIG}",
                parse_mode="html",
            )
        except Exception as e:
            try:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass

    asyncio.create_task(_bootstrap(client))
