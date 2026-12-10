"""VoicePlay: play audio/video in Telegram voice chats.

Uses py-tgcalls 1.2.5 (the last Telethon-compatible release).

Commands:
- .پخش اهنگ / .پخش آهنگ → reply to audio; queue and play in voice chat
- .پخش ویدیو            → reply to video; queue and play in voice chat
- .توقف پخش             → stop playback and leave the call

Behavior:
- First track starts immediately. Subsequent tracks are queued.
- ⏭ (skip) REMOVES the current track from the queue, then plays the next.
- Quality selector appears only for VIDEO tracks.
- The user's original .پخش command message is deleted after the panel appears.
"""

import asyncio
import logging

from telethon import events
from telethon.tl.custom import Button

from selfbot.config import config

log = logging.getLogger("selfbot.voiceplay")
SIG = "🎧 Jesus Self | پخش مدیا"

# ---- py-tgcalls v1.2.5 import ----
HAS_CALLS = False
GroupCallFactory = None
try:
    from pytgcalls import GroupCallFactory  # type: ignore
    HAS_CALLS = True
    log.info("py-tgcalls v1 (Telethon) ready")
except Exception as e:
    log.warning(f"py-tgcalls not available ({e}); voice-call streaming disabled")

PLAYLISTS = {}      # uid -> {chat_id, tracks, current, playing, paused, quality, panel_id, group_call}

_VIDEO_QUALITIES = ("480p", "720p", "1080p", "360p")


def _fmt_dur(sec):
    try:
        sec = int(sec)
    except Exception:
        return "--:--"
    return f"{sec // 60:02d}:{sec % 60:02d}"


async def _get_group_call(client, uid, chat_id):
    """Return (and cache) a GroupCall for this uid+chat."""
    if not HAS_CALLS or GroupCallFactory is None:
        return None
    pl = PLAYLISTS.setdefault(uid, {})
    gc = pl.get("group_call")
    if gc is not None:
        return gc
    try:
        factory = GroupCallFactory(client)
        gc = factory.get_file_group_call()
        pl["group_call"] = gc
        return gc
    except Exception as e:
        log.exception(f"[voiceplay] cannot create GroupCall: {e}")
        return None


def _build_ui(uid):
    pl = PLAYLISTS.get(uid)
    if not pl or not pl.get("tracks"):
        return (
            "🎧 <b>پلی‌لیست خالی است</b>\n\n"
            "روی یک فایل صوتی یا ویدیو ریپلای کن و بزن:\n"
            "• <code>.پخش اهنگ</code> برای موسیقی\n"
            "• <code>.پخش ویدیو</code> برای ویدیو\n\n"
            f"<i>{SIG}</i>",
            None,
        )

    tracks = pl["tracks"]
    cur = pl.get("current", 0)
    playing = pl.get("playing", False)
    paused = pl.get("paused", False)

    state = "⏹ خالی"
    if tracks:
        if paused:
            state = "⏸ موقتاً متوقف"
        elif playing:
            state = "▶️ در حال پخش"
        else:
            state = "⏹ آماده"

    track = tracks[cur] if 0 <= cur < len(tracks) else None
    quality = pl.get("quality", "480p")

    lines = [f"🎧 <b>پلی‌لیست</b> — {len(tracks)} آیتم | {state}", ""]
    if track:
        icon = "🎬" if track.get("kind") == "video" else "🎵"
        lines.append(f"{icon} <b>در حال پخش:</b> {track['title']} <i>({_fmt_dur(track.get('duration', 0))})</i>")
        if track.get("kind") == "video":
            lines.append(f"🎬 <b>کیفیت:</b> {quality}")
        lines.append("")

    lines.append("<b>📃 صف پخش:</b>")
    for i, t in enumerate(tracks):
        marker = "▶️" if i == cur else "•"
        icon = "🎬" if t.get("kind") == "video" else "🎵"
        lines.append(f"{marker} {icon} <code>{i+1:02d}.</code> {t['title']}")

    text = "\n".join(lines)
    rows = [[
        Button.inline("⏮", data="vp_prev"),
        Button.inline("⏸", data="vp_pause"),
        Button.inline("▶️", data="vp_resume"),
        Button.inline("⏹", data="vp_stop"),
        Button.inline("⏭", data="vp_next"),
    ]]
    if track and track.get("kind") == "video":
        rows.append([
            Button.inline(f"🎬 {quality}", data="vp_quality"),
            Button.inline("⏪ ۱۰s", data="vp_seek_back"),
            Button.inline("⏩ ۱۰s", data="vp_seek_fwd"),
        ])
    rows.append([Button.inline("🔄 بروزرسانی", data="vp_refresh")])
    return text, rows


async def _refresh_panel(client, uid, event=None):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return
    text, rows = _build_ui(uid)
    if event is not None:
        try:
            await event.edit(text, buttons=rows, parse_mode="html")
            return
        except Exception as e:
            log.debug(f"[voiceplay] event.edit failed: {e}")
    panel_id = pl.get("panel_id")
    chat_id = pl.get("chat_id")
    if panel_id and chat_id:
        try:
            await client.edit_message(chat_id, panel_id, text, buttons=rows, parse_mode="html")
        except Exception as e:
            log.debug(f"[voiceplay] panel edit failed: {e}")


async def _play_current(client, uid, event=None):
    pl = PLAYLISTS.get(uid)
    if not pl or not pl.get("tracks"):
        return
    cur = pl.get("current", 0)
    if not (0 <= cur < len(pl["tracks"])):
        return
    track = pl["tracks"][cur]
    chat_id = pl["chat_id"]

    gc = await _get_group_call(client, uid, chat_id)
    if not gc:
        pl["playing"] = False
        await _refresh_panel(client, uid, event)
        return

    try:
        # Join the voice chat if we haven't yet
        if not getattr(gc, "is_connected", False):
            await gc.start(chat_id)
            # give the call a moment to establish
            await asyncio.sleep(1.2)

        await gc.change_stream(track["path"])
        pl["playing"] = True
        pl["paused"] = False
        log.info(f"[voiceplay] playing uid={uid} '{track['title']}' in {chat_id}")
    except Exception as e:
        log.exception(f"[voiceplay] play failed: {e}")
        pl["playing"] = False

    await _refresh_panel(client, uid, event)


async def _leave_call(client, uid):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return
    gc = pl.get("group_call")
    if gc is not None:
        try:
            await gc.stop()
        except Exception:
            pass
        pl["group_call"] = None
    pl["playing"] = False
    pl["paused"] = False


async def _delayed_delete(client, chat_id, msg_id, seconds):
    try:
        await asyncio.sleep(seconds)
        await client.delete_messages(chat_id, [msg_id])
    except Exception:
        pass


def _guess_title(msg):
    try:
        if getattr(msg, "audio", None):
            a = msg.audio
            parts = [getattr(a, "performer", None), getattr(a, "title", None)]
            parts = [p for p in parts if p]
            if parts:
                return " – ".join(parts)
        f = getattr(msg, "file", None)
        if f and getattr(f, "name", None):
            return f.name
        if getattr(msg, "video", None):
            return "ویدیو"
    except Exception:
        pass
    return "بدون نام"


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)

    async def _prepare(event, kind):
        uid = event.sender_id
        replied = None
        try:
            if not event.is_reply:
                await event.edit("❌ روی یک پیام صوتی/ویدیویی ریپلای کن و دوباره بزن.")
                return
            replied = await event.get_reply_message()
            if not replied or not (replied.media or replied.document):
                await event.edit("❌ پیام ریپلای‌شده مدیا ندارد.")
                return
            if kind == "audio" and not (replied.audio or replied.voice or replied.document):
                await event.edit("❌ این پیام فایل صوتی ندارد.")
                return
            if kind == "video" and not (replied.video or replied.document):
                await event.edit("❌ این پیام ویدیو ندارد.")
                return

            await event.edit("⏳ در حال دانلود...")
            path = await client.download_media(replied, file=f"/tmp/vp_{uid}_{replied.id}")
            if not path:
                await event.edit("❌ دانلود ناموفق.")
                return

            duration = 0
            try:
                if replied.audio and replied.audio.duration:
                    duration = replied.audio.duration
                elif replied.video and replied.video.duration:
                    duration = replied.video.duration
            except Exception:
                pass

            track = {
                "kind": kind,
                "title": _guess_title(replied),
                "path": path,
                "duration": duration,
            }

            chat_id = event.chat_id
            pl = PLAYLISTS.get(uid)
            if not pl or pl.get("chat_id") != chat_id:
                if pl and pl.get("chat_id") != chat_id:
                    await _leave_call(client, uid)
                pl = {
                    "chat_id": chat_id,
                    "tracks": [],
                    "current": 0,
                    "playing": False,
                    "paused": False,
                    "quality": "480p",
                    "panel_id": None,
                    "group_call": None,
                }
                PLAYLISTS[uid] = pl

            was_empty = not pl["tracks"]
            pl["tracks"].append(track)
            if was_empty:
                pl["current"] = 0

            # Send / update panel
            text, rows = _build_ui(uid)
            sent = False
            if pl.get("panel_id"):
                try:
                    await client.edit_message(pl["chat_id"], pl["panel_id"], text, buttons=rows, parse_mode="html")
                    sent = True
                except Exception:
                    pass
            if not sent:
                try:
                    msg = await client.send_message(pl["chat_id"], text, buttons=rows, parse_mode="html")
                    pl["panel_id"] = msg.id
                except Exception:
                    try:
                        msg = await client.send_message(pl["chat_id"], text, parse_mode="html")
                        pl["panel_id"] = msg.id
                    except Exception as e2:
                        log.exception(f"[voiceplay] panel send failed: {e2}")

            # Try to play
            if was_empty or not pl.get("playing"):
                try:
                    await _play_current(client, uid)
                except Exception as e:
                    log.exception(f"[voiceplay] _play_current crashed: {e}")

            # Delete the user's ⏳ message
            try:
                await event.delete()
            except Exception:
                pass

            # If playback failed, show a short warning
            if not pl.get("playing"):
                try:
                    warn = await client.send_message(
                        chat_id,
                        "⚠️ <b>پنل بالا فعال است اما صدا در کال پخش نشد.</b>\n"
                        "دلایل احتمالی:\n"
                        "• گروه ویس‌چت فعال ندارد\n"
                        "• موتور پخش (py-tgcalls) روی این سرور با خطا مواجه شد\n"
                        "• حساب سلف اجازه ورود به کال را ندارد\n\n"
                        "لاگ سرور را بررسی کنید.",
                        parse_mode="html",
                    )
                    asyncio.create_task(_delayed_delete(client, chat_id, warn.id, 20))
                except Exception:
                    pass
        except Exception as e:
            log.exception(f"[voiceplay] prepare error: {e}")
            try:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پخش (?:اهنگ|آهنگ)$"))
    async def cmd_audio(event):
        await _prepare(event, "audio")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پخش ویدیو$"))
    async def cmd_video(event):
        await _prepare(event, "video")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:توقف پخش|پخش توقف)$"))
    async def cmd_stop(event):
        uid = event.sender_id
        pl = PLAYLISTS.get(uid)
        if pl:
            pl["tracks"].clear()
        await _leave_call(client, uid)
        await _refresh_panel(client, uid)
        try:
            await event.edit("⏹ پخش متوقف شد و از کال خارج شدم.")
        except Exception:
            pass

    @client.on(events.CallbackQuery(pattern=rb"^vp_"))
    async def on_callback(event):
        uid = event.sender_id
        data = event.data.decode("utf-8") if isinstance(event.data, bytes) else str(event.data)
        pl = PLAYLISTS.get(uid)
        if not pl:
            await event.answer("پلی‌لیستی وجود ندارد.", alert=True)
            return
        gc = pl.get("group_call")
        try:
            if data == "vp_pause":
                if not pl.get("playing"):
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                    return
                if gc:
                    try:
                        gc.pause_playout()
                    except Exception as e:
                        log.debug(f"[voiceplay] pause err: {e}")
                pl["paused"] = True
                await event.answer("⏸")
                await _refresh_panel(client, uid, event)
                return

            if data == "vp_resume":
                if not pl.get("playing"):
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                    return
                if gc:
                    try:
                        gc.resume_playout()
                    except Exception as e:
                        log.debug(f"[voiceplay] resume err: {e}")
                pl["paused"] = False
                await event.answer("▶️")
                await _refresh_panel(client, uid, event)
                return

            if data == "vp_stop":
                pl["tracks"].clear()
                await _leave_call(client, uid)
                await event.answer("⏹ متوقف شد")
                await _refresh_panel(client, uid, event)
                return

            if data == "vp_next":
                if not pl.get("tracks"):
                    await event.answer("لیست خالی است.", alert=True)
                    return
                cur = pl.get("current", 0)
                pl["tracks"].pop(cur)
                if not pl["tracks"]:
                    pl["current"] = 0
                    await _leave_call(client, uid)
                    await event.answer("آخرین آهنگ حذف شد")
                    await _refresh_panel(client, uid, event)
                    return
                if cur >= len(pl["tracks"]):
                    cur = 0
                pl["current"] = cur
                await event.answer("⏭")
                await _play_current(client, uid, event)
                return

            if data == "vp_prev":
                if not pl.get("tracks"):
                    await event.answer("لیست خالی است.", alert=True)
                    return
                cur = max(0, pl.get("current", 0) - 1)
                pl["current"] = cur
                await event.answer("⏮")
                await _play_current(client, uid, event)
                return

            if data == "vp_quality":
                cur = pl.get("current", 0)
                if not (0 <= cur < len(pl["tracks"])) or pl["tracks"][cur].get("kind") != "video":
                    await event.answer("کیفیت فقط برای ویدیو", alert=True)
                    return
                idx = _VIDEO_QUALITIES.index(pl.get("quality", "480p"))
                pl["quality"] = _VIDEO_QUALITIES[(idx + 1) % len(_VIDEO_QUALITIES)]
                await event.answer(f"🎬 {pl['quality']}")
                await _refresh_panel(client, uid, event)
                return

            if data == "vp_seek_fwd":
                await event.answer("پرش در نسخه فعلی پشتیبانی نمی‌شود.", alert=True)
                return
            if data == "vp_seek_back":
                await event.answer("پرش در نسخه فعلی پشتیبانی نمی‌شود.", alert=True)
                return

            if data == "vp_refresh":
                await event.answer("🔄")
                await _refresh_panel(client, uid, event)
                return
        except Exception as e:
            log.exception(f"[voiceplay] cb err: {e}")
            try:
                await event.answer(f"خطا: {e}", alert=True)
            except Exception:
                pass
