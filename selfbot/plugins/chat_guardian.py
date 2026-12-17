"""Chat Guardian: saves deleted / self-destructing / edited private messages to Saved Messages.

Per-user toggles are read from DB (g_deleted, g_selfdestruct, g_edited).
Only handles PRIVATE chats from real users (not bots/groups).
"""
import logging
from datetime import datetime

from telethon import events
from telethon.extensions.html import escape as _esc

from selfbot.config import config
from selfbot import premium_emoji

log = logging.getLogger("selfbot.chat_guardian")


class _SkipMedia(Exception):
    """Sentinel raised to skip media download for non-downloadable media (e.g. link previews)."""

SIGNATURE_TEXT = "Jesus Self | نگهبان چت"
SIGNATURE = "🛡 " + SIGNATURE_TEXT
_MSG_CACHE = {}
_CACHE_MAX = 500


async def _deco(client, *emojis) -> dict:
    """Map each plain emoji to a premium-HTML fragment (falls back to itself)."""
    out = {}
    for emoji in emojis:
        try:
            out[emoji] = await premium_emoji.decorate(client, emoji)
        except Exception:
            out[emoji] = emoji
    return out


def _fmt_dt(dt) -> str:
    try:
        import pytz
        tz = pytz.timezone("Asia/Tehran")
        if dt.tzinfo is None:
            import datetime as _dtmod
            dt = dt.replace(tzinfo=_dtmod.timezone.utc)
        return dt.astimezone(tz).strftime("%Y/%m/%d %H:%M")
    except Exception:
        try:
            import pytz
            return datetime.now(pytz.timezone("Asia/Tehran")).strftime("%Y/%m/%d %H:%M")
        except Exception:
            return datetime.now().strftime("%Y/%m/%d %H:%M")


def _cache_put(chat_id, msg_id, data):
    # Only cache PRIVATE chats (positive user IDs, not groups/channels with negative IDs)
    try:
        cid = int(chat_id)
    except Exception:
        return
    if cid < 0:
        return
    _MSG_CACHE[(chat_id, msg_id)] = data
    if len(_MSG_CACHE) > _CACHE_MAX:
        for k in list(_MSG_CACHE.keys())[:100]:
            _MSG_CACHE.pop(k, None)


def register(client) -> None:
    _me_id = {"v": None}

    async def _flags():
        if _me_id["v"] is None:
            try:
                me = await client.get_me()
                _me_id["v"] = me.id
            except Exception:
                return {}
        try:
            from bot.database import get_feature_flags
            return await get_feature_flags(_me_id["v"])
        except Exception:
            return {}

    @client.on(events.NewMessage(incoming=True))
    async def _on_new(event: events.NewMessage.Event) -> None:
        if not event.is_private:
            return
        try:
            if int(event.chat_id) < 0:
                return
        except Exception:
            return
        try:
            sender = await event.get_sender()
            if getattr(sender, "bot", False):
                return
        except Exception:
            pass
        msg = event.message
        try:
            sender = await msg.get_sender()
            name = getattr(sender, "first_name", None) or "نامشخص"
            flags = await _flags()
            cache_data = {
                "text": msg.raw_text or "",
                "sender_id": msg.sender_id,
                "sender_name": name,
                "date": msg.date,
                "has_media": bool(msg.media),
                "media_bytes": None,
                "media_type": None,
            }
            # اگر گزینه ذخیره پیام حذف شده روشن است و مدیا دارد، همین حالا مدیا را دانلود و کش کن
            if msg.media and flags.get("g_deleted", True):
                # ── Skip non-downloadable media (link previews / web pages) ──
                # A message with a link preview has .media = MessageMediaWebPage,
                # but download_media on it can return the HTML of the article,
                # which was previously saved as a .html file. Skip those.
                try:
                    from telethon.tl.types import MessageMediaWebPage as _MMWP
                    if isinstance(msg.media, _MMWP):
                        raise _SkipMedia()
                except _SkipMedia:
                    pass  # leave media_bytes=None → text-only save
                except Exception:
                    pass
                else:
                    try:
                        data = await client.download_media(msg, file=bytes)
                        if data:
                            cache_data["media_bytes"] = data
                            # Determine an explicit filename + mime so
                            # `send_file` never has to guess (guessing was
                            # producing .html files in some cases).
                            fname = None
                            mime = ""
                            try:
                                fobj = getattr(msg, "file", None)
                                if fobj is not None:
                                    fname = getattr(fobj, "name", None)
                                    mime = (getattr(fobj, "mime_type", "") or "").lower()
                            except Exception:
                                pass
                            if msg.photo:
                                cache_data["media_type"] = "photo"
                                if not fname:
                                    fname = "photo.jpg"
                                if not mime:
                                    mime = "image/jpeg"
                            elif msg.video:
                                cache_data["media_type"] = "video"
                                if not fname:
                                    fname = "video.mp4"
                                if not mime:
                                    mime = "video/mp4"
                            elif msg.voice:
                                cache_data["media_type"] = "voice"
                                if not fname:
                                    fname = "voice.ogg"
                                if not mime:
                                    mime = "audio/ogg"
                            elif msg.document:
                                cache_data["media_type"] = "document"
                            elif msg.audio:
                                cache_data["media_type"] = "audio"
                                if not fname:
                                    fname = "audio.mp3"
                                if not mime:
                                    mime = "audio/mpeg"
                            else:
                                cache_data["media_type"] = "file"
                            if not fname:
                                _ext_map = {
                                    "image/jpeg": ".jpg", "image/png": ".png",
                                    "image/webp": ".webp", "image/gif": ".gif",
                                    "video/mp4": ".mp4", "audio/mpeg": ".mp3",
                                    "audio/ogg": ".ogg", "application/pdf": ".pdf",
                                }
                                fname = "file" + _ext_map.get(mime, ".bin")
                            cache_data["filename"] = fname
                            cache_data["mime"] = mime or None
                    except Exception as e:
                        log.warning(f"مدیا ذخیره نشد: {e}")
            _cache_put(event.chat_id, msg.id, cache_data)
        except Exception:
            pass

        if not msg.media:
            return
        flags = await _flags()
        if not flags.get("g_selfdestruct", True):
            return
        is_ttl = bool(getattr(msg.media, "ttl_seconds", None))
        if not is_ttl:
            return
        try:
            data = await client.download_media(msg, file=bytes)
            if not data:
                return
            name = "نامشخص"
            try:
                snd = await msg.get_sender()
                name = getattr(snd, "first_name", None) or "نامشخص"
            except Exception:
                pass
            d = await _deco(client, "💥", "👤", "📅", "🛡")
            signature = f"{d['🛡']} {SIGNATURE_TEXT}"
            caption = (
                f"{d['💥']} <b>مدیای نابود شونده ذخیره شد</b>\n\n"
                f"<blockquote>این رسانه پس از مشاهده نابود می‌شد و اکنون در امان است.</blockquote>\n\n"
                f"{d['👤']} <b>از:</b> {_esc(name)} (<code>{msg.sender_id}</code>)\n"
                f"{d['📅']} <b>تاریخ:</b> {_fmt_dt(msg.date)}\n\n"
                f"{signature}"
            )
            await client.send_file("me", data, caption=caption, parse_mode="html")
            log.info("Saved self-destructing media from %s", msg.sender_id)
        except Exception as e:
            log.warning(f"selfdestruct save failed: {e}")

    @client.on(events.MessageEdited(incoming=True))
    async def _on_edited(event: events.MessageEdited.Event) -> None:
        if not event.is_private:
            return
        try:
            sender = await event.get_sender()
            if getattr(sender, "bot", False):
                return
        except Exception:
            pass
        flags = await _flags()
        if not flags.get("g_edited", True):
            return
        msg = event.message
        cached = _MSG_CACHE.get((event.chat_id, msg.id))
        new_text = msg.raw_text or ""
        # If we never cached the original message (e.g. bot restarted after it
        # was sent), we CANNOT know whether anything actually changed. Emitting
        # an announcement here causes false-positive spam («Original: نامشخص»).
        # Just cache the current text silently and wait for a real change.
        if not cached:
            try:
                sender = await msg.get_sender()
                name = getattr(sender, "first_name", None) or "نامشخص"
            except Exception:
                name = "نامشخص"
            _cache_put(event.chat_id, msg.id, {
                "text": new_text,
                "sender_id": msg.sender_id,
                "sender_name": name,
                "date": msg.date,
                "has_media": bool(msg.media),
                "media_bytes": None,
                "media_type": None,
            })
            return
        old_text = cached.get("text") or ""
        # Skip false-positive edits: if text is unchanged, do nothing
        if old_text.strip() == new_text.strip():
            cached["text"] = new_text
            _MSG_CACHE[(event.chat_id, msg.id)] = cached
            return
        try:
            sender = await msg.get_sender()
            name = getattr(sender, "first_name", None) or "نامشخص"
        except Exception:
            name = "نامشخص"
        d = await _deco(client, "✏️", "👤", "📅", "🛡")
        signature = f"{d['🛡']} {SIGNATURE_TEXT}"
        body = (
            f"{d['✏️']} <b>پیام ویرایش شد</b>\n\n"
            f"<blockquote><b>Original:</b>\n{_esc(old_text)}</blockquote>\n\n"
            f"<blockquote><b>Edited:</b>\n{_esc(new_text)}</blockquote>\n\n"
            f"{d['👤']} <b>از:</b> {_esc(name)} (<code>{msg.sender_id}</code>)\n"
            f"{d['📅']} <b>تاریخ:</b> {_fmt_dt(msg.date)}\n\n"
            f"{signature}"
        )
        try:
            await client.send_message("me", body, parse_mode="html")
            if cached:
                cached["text"] = new_text
                _MSG_CACHE[(event.chat_id, msg.id)] = cached
        except Exception as e:
            log.warning(f"edited save failed: {e}")

    @client.on(events.MessageDeleted())
    async def _on_deleted(event: events.MessageDeleted.Event) -> None:
        ids = list(event.deleted_ids or [])
        if not ids and getattr(event, "deleted_id", None):
            ids = [event.deleted_id]
        # event.chat_id can be None for private-chat deletions; try to recover it from cache
        try:
            cid = int(event.chat_id) if event.chat_id is not None else None
        except Exception:
            cid = None
        if cid is not None and cid < 0:
            return
        for msg_id in ids:
            cached = None
            if cid is not None:
                cached = _MSG_CACHE.pop((cid, msg_id), None)
            if not cached:
                # Fallback: match by message_id only; cached entries are already private-only
                for k in list(_MSG_CACHE.keys()):
                    if k[1] == msg_id:
                        cached = _MSG_CACHE.pop(k, None)
                        break
            if not cached:
                continue
            if not cached:
                continue
            flags = await _flags()
            if not flags.get("g_deleted", True):
                continue
            text = cached["text"] or ""
            if not text and not cached["has_media"]:
                continue
            d = await _deco(client, "🗑", "👤", "📅", "🛡")
            signature = f"{d['🛡']} {SIGNATURE_TEXT}"
            safe_text = _esc(text) if text else '(فقط رسانه بود)'
            body = (
                f"{d['🗑']} <b>پیام حذف شد</b>\n\n"
                f"<blockquote>{safe_text}</blockquote>\n\n"
                f"{d['👤']} <b>از:</b> {_esc(cached['sender_name'])} (<code>{cached['sender_id']}</code>)\n"
                f"{d['📅']} <b>تاریخ:</b> {_fmt_dt(cached['date'])}\n\n"
                f"{signature}"
            )
            try:
                media_bytes = cached.get("media_bytes")
                media_type = cached.get("media_type")
                if media_bytes and media_type:
                    # Send the media wrapped in a NAMED BytesIO so Telegram
                    # receives an explicit filename+mime and never guesses.
                    # Guessing was the root cause of the .html files.
                    import io as _io
                    bio = _io.BytesIO(media_bytes)
                    bio.name = cached.get("filename") or "saved.bin"
                    send_kwargs = {"caption": body, "parse_mode": "html"}
                    _mime = cached.get("mime")
                    if _mime:
                        send_kwargs["mime_type"] = _mime
                    try:
                        await client.send_file("me", bio, **send_kwargs)
                    except Exception as _send_err:
                        log.warning(f"named send failed ({_send_err}); falling back to text-only")
                        await client.send_message("me", body, parse_mode="html")
                    else:
                        log.info(f"Saved deleted {media_type} from {cached['sender_id']}")
                else:
                    await client.send_message("me", body, parse_mode="html")
                    log.info("Saved deleted message from %s", cached['sender_id'])
            except Exception as e:
                log.warning(f"deleted save failed: {e}")
