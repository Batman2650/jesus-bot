"""VoicePlay: play audio/video in Telegram voice chats using py-tgcalls v2 (PyTgCalls).

Commands:
- .پخش اهنگ / .پخش آهنگ → reply to audio; queue and play in voice chat
- .پخش ویدیو            → reply to video; queue and play in voice chat
- .توقف پخش             → stop playback and leave the call
- .وضعیت پخش            → diagnostics (py-tgcalls, ffmpeg, playlist state)

Behavior:
- First track starts immediately. Subsequent tracks are queued.
- ⏭ (skip) REMOVES the current track from the queue, then plays the next.
- Quality selector appears only for VIDEO tracks.
"""

import asyncio
import html as _html
import logging
import shutil
import tempfile
from pathlib import Path

from telethon import events
from telethon.tl.custom import Button

from selfbot.config import config

log = logging.getLogger("selfbot.voiceplay")
SIG = "🎧 Jesus Self | پخش مدیا"

# ---- py-tgcalls v2 import ----
HAS_CALLS = False
PyTgCalls = None
MediaStream = None
try:
    from pytgcalls import PyTgCalls
    from pytgcalls.types import MediaStream
    try:
        from pytgcalls.types import AudioQuality, VideoQuality
    except Exception:
        AudioQuality = None
        VideoQuality = None
    HAS_CALLS = True
    log.info("py-tgcalls v2 (PyTgCalls) ready")
except Exception as e:
    HAS_CALLS = False
    AudioQuality = None
    VideoQuality = None
    log.warning(f"py-tgcalls not available ({e}); voice-call streaming disabled")

FFMPEG_BIN = shutil.which("ffmpeg")
if FFMPEG_BIN:
    log.info(f"ffmpeg ready: {FFMPEG_BIN}")
else:
    log.warning("ffmpeg not found on PATH; voice playback will not work")

CALLS = {}      # uid -> PyTgCalls instance
PLAYLISTS = {}  # uid -> {chat_id, tracks, current, playing, paused, quality, panel_id, last_error}

_VIDEO_QUALITIES = ("480p", "720p", "1080p", "360p")


def _fmt_dur(sec):
    try:
        sec = int(sec)
    except Exception:
        return "--:--"
    return f"{sec // 60:02d}:{sec % 60:02d}"


async def _get_calls(client, uid):
    """Create (and cache) a PyTgCalls instance for the given account."""
    if not HAS_CALLS or PyTgCalls is None:
        return None
    app = CALLS.get(uid)
    if app is not None:
        return app
    try:
        app = PyTgCalls(client)
        try:
            await app.start()
        except Exception as e:
            # Some versions auto-start on first play(); don't fail here.
            log.debug(f"[voiceplay] PyTgCalls.start() warning: {e}")
        CALLS[uid] = app
        log.info(f"[voiceplay] PyTgCalls initialized for uid={uid}")
        return app
    except Exception as e:
        log.exception(f"[voiceplay] cannot create PyTgCalls: {e}")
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
        _title = _html.escape(str(track.get('title') or 'بدون نام'))
        lines.append(f"{icon} <b>در حال پخش:</b> {_title} <i>({_fmt_dur(track.get('duration', 0))})</i>")
        if track.get("kind") == "video":
            lines.append(f"🎬 <b>کیفیت:</b> {quality}")
        lines.append("")

    lines.append("<b>📃 صف پخش:</b>")
    for i, t in enumerate(tracks):
        marker = "▶️" if i == cur else "•"
        icon = "🎬" if t.get("kind") == "video" else "🎵"
        _t = _html.escape(str(t.get('title') or 'بدون نام'))
        lines.append(f"{marker} {icon} <code>{i+1:02d}.</code> {_t}")

    text = "\n".join(lines)
    if len(text) > 3800:
        text = text[:3800] + "\n…"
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


async def _safe_send_panel(client, chat_id, text, rows):
    """Send the panel with buttons — never fall back to a button-less message."""
    try:
        return await client.send_message(chat_id, text, buttons=rows, parse_mode="html", link_preview=False)
    except Exception as e1:
        log.warning(f"[voiceplay] panel send (html) failed: {e1}")
    try:
        return await client.send_message(chat_id, text, buttons=rows, link_preview=False)
    except Exception as e2:
        log.exception(f"[voiceplay] panel send (plain) failed: {e2}")
    try:
        return await client.send_message(chat_id, "🎧 Jesus Self | پخش مدیا", buttons=rows, link_preview=False)
    except Exception as e3:
        log.exception(f"[voiceplay] panel send (minimal) failed: {e3}")
    return None


async def _safe_edit_panel(client, chat_id, panel_id, text, rows, event=None):
    """Try to edit panel; return True on success."""
    if event is not None:
        try:
            await event.edit(text, buttons=rows, parse_mode="html")
            return True
        except Exception as e:
            log.debug(f"[voiceplay] event.edit failed: {e}")
    if panel_id and chat_id:
        try:
            await client.edit_message(chat_id, panel_id, text, buttons=rows, parse_mode="html")
            return True
        except Exception as e:
            log.debug(f"[voiceplay] panel edit (html) failed: {e}")
        try:
            await client.edit_message(chat_id, panel_id, text, buttons=rows)
            return True
        except Exception as e:
            log.debug(f"[voiceplay] panel edit (plain) failed: {e}")
    return False


async def _refresh_panel(client, uid, event=None):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return
    text, rows = _build_ui(uid)
    panel_id = pl.get("panel_id")
    chat_id = pl.get("chat_id")
    if await _safe_edit_panel(client, chat_id, panel_id, text, rows, event=event):
        return
    msg = await _safe_send_panel(client, chat_id, text, rows)
    if msg is not None:
        pl["panel_id"] = msg.id


async def _play_current(client, uid, event=None):
    pl = PLAYLISTS.get(uid)
    if not pl or not pl.get("tracks"):
        return
    cur = pl.get("current", 0)
    if not (0 <= cur < len(pl["tracks"])):
        return
    track = pl["tracks"][cur]
    chat_id = pl["chat_id"]

    src = track.get("path")
    log.info(f"[voiceplay] play_current uid={uid} track='{track.get('title')}' src={src}")
    if not src or not Path(src).exists():
        pl["playing"] = False
        pl["last_error"] = f"file not found: {src}"
        await _refresh_panel(client, uid, event)
        return

    app = await _get_calls(client, uid)
    if not app:
        pl["playing"] = False
        pl["last_error"] = "PyTgCalls unavailable"
        await _refresh_panel(client, uid, event)
        return

    try:
        # v2: play() takes a MediaStream built from the file path.
        # Use HIGHEST quality for audio and video when available.
        try:
            _stream_kwargs = {}
            if AudioQuality is not None:
                _aq = getattr(AudioQuality, "HIGH", None) or getattr(AudioQuality, "STUDIO", None)
                if _aq is not None:
                    _stream_kwargs["audio_parameters"] = _aq
            if track.get("kind") == "video" and VideoQuality is not None:
                _vq = (getattr(VideoQuality, "HD_1080p", None)
                       or getattr(VideoQuality, "FULL_HD", None)
                       or getattr(VideoQuality, "HD_720p", None))
                if _vq is not None:
                    _stream_kwargs["video_parameters"] = _vq
            _stream = MediaStream(src, **_stream_kwargs) if _stream_kwargs else MediaStream(src)
        except Exception as _sq:
            log.debug(f"[voiceplay] stream quality kwargs failed: {_sq}; using defaults")
            _stream = MediaStream(src)
        await app.play(chat_id, _stream)
        # give the call a moment to establish
        await asyncio.sleep(1.2)
        pl["playing"] = True
        pl["paused"] = False
        pl["last_error"] = None
        log.info(f"[voiceplay] PLAYING uid={uid} '{track['title']}' in {chat_id}")
    except Exception as e:
        _ename = type(e).__name__
        _emsg = str(e)
        pl["playing"] = False
        pl["last_error"] = f"{_ename}: {_emsg}"
        log.exception(f"[voiceplay] play failed ({_ename}): {_emsg}")

    await _refresh_panel(client, uid, event)


async def _leave_call(client, uid):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return
    app = CALLS.get(uid)
    chat_id = pl.get("chat_id")
    if app is not None and chat_id:
        try:
            await app.leave_call(chat_id)
        except Exception as e:
            log.debug(f"[voiceplay] leave_call: {e}")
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
            # Download to a per-user directory so Telethon keeps the file extension.
            _tmpbase = Path(tempfile.gettempdir()) / "jesus_vp" / str(uid)
            _tmpbase.mkdir(parents=True, exist_ok=True)
            path = await client.download_media(replied, file=str(_tmpbase))
            if not path:
                await event.edit("❌ دانلود ناموفق.")
                return
            log.info(f"[voiceplay] downloaded to {path}")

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
                    "last_error": None,
                }
                PLAYLISTS[uid] = pl

            was_empty = not pl["tracks"]
            pl["tracks"].append(track)
            if was_empty:
                pl["current"] = 0

            # Send / update panel FIRST so the user sees buttons immediately
            text, rows = _build_ui(uid)
            if not await _safe_edit_panel(client, pl["chat_id"], pl.get("panel_id"), text, rows):
                msg = await _safe_send_panel(client, pl["chat_id"], text, rows)
                if msg is not None:
                    pl["panel_id"] = msg.id

            # Then try to play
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

            # If playback failed, show a concise diagnostic warning
            if not pl.get("playing"):
                _err = pl.get("last_error") or "unknown"
                _ff = shutil.which("ffmpeg") or "missing"
                _ptg = "OK" if HAS_CALLS else "not installed"
                try:
                    warn = await client.send_message(
                        chat_id,
                        "⚠️ <b>صدا در کال پخش نشد.</b>\n\n"
                        f"🔧 py-tgcalls: <code>{_ptg}</code>\n"
                        f"🔧 ffmpeg: <code>{_ff}</code>\n"
                        f"🔧 خطای آخر: <code>{_html.escape(str(_err))[:300]}</code>\n\n"
                        "اگر py-tgcalls و ffmpeg هر دو OK هستند:\n"
                        "• مطمئن شو یک <b>ویس‌چت زنده</b> در همین گروه ساخته شده (نه فقط گروه عادی)\n"
                        "• مطمئن شو حساب سلف ادمین گروه است\n"
                        "• دستور <code>.وضعیت پخش</code> را بزن\n\n"
                        "لاگ سرور حاوی خطای دقیق '[voiceplay]' است.",
                        parse_mode="html",
                    )
                    asyncio.create_task(_delayed_delete(client, chat_id, warn.id, 30))
                except Exception:
                    pass
        except Exception as e:
            log.exception(f"[voiceplay] prepare error: {e}")
            _msg = f"❌ خطا: <code>{_html.escape(str(e))}</code>"
            try:
                await event.edit(_msg, parse_mode="html")
            except Exception:
                try:
                    await event.edit(str(e))
                except Exception:
                    pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پخش\s+(?:اهنگ|آهنگ)\s*$"))
    async def cmd_audio(event):
        await _prepare(event, "audio")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پخش\s+ویدیو\s*$"))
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

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:وضعیت|دیباگ) پخش$"))
    async def cmd_debug(event):
        import shutil as _sh
        _ff = _sh.which("ffmpeg") or "نصب نیست"
        me_id = event.sender_id
        pl = PLAYLISTS.get(me_id)
        _state = "بدون پلی‌لیست"
        if pl:
            _state = (f"tracks={len(pl.get('tracks') or [])}, current={pl.get('current')}, "
                      f"playing={pl.get('playing')}, paused={pl.get('paused')}, "
                      f"chat={pl.get('chat_id')}")
        try:
            import pytgcalls as _ptg
            _ptg_v = getattr(_ptg, "__version__", "?")
        except Exception as _e:
            _ptg_v = f"import failed: {type(_e).__name__}: {_e}"
        try:
            import ntgcalls as _ntg
            _ntg_v = getattr(_ntg, "__version__", "?")
        except Exception as _e:
            _ntg_v = f"import failed: {type(_e).__name__}: {_e}"
        _err = (pl.get("last_error") if pl else None) or "—"
        # Check if the current chat actually has an active voice chat
        _vc = "?"
        try:
            from telethon.tl.functions.channels import GetFullChannelRequest
            from telethon.tl.functions.messages import GetFullChatRequest
            from telethon.tl.types import Channel, Chat
            ent = await event.get_chat()
            if isinstance(ent, Channel):
                full = await client(GetFullChannelRequest(ent))
                _vc = "active" if getattr(full.full_chat, "call", None) else "no active voice chat"
            elif isinstance(ent, Chat):
                full = await client(GetFullChatRequest(ent.id))
                _vc = "active" if getattr(full.full_chat, "call", None) else "no active voice chat"
            else:
                _vc = "not a group/channel"
        except Exception as _e:
            _vc = f"check failed: {type(_e).__name__}"
        txt = (
            "🎧 <b>وضعیت موتور پخش</b>\n\n"
            f"• py-tgcalls: <code>{'OK' if HAS_CALLS else 'FAILED'}</code>\n"
            f"• py-tgcalls version: <code>{_html.escape(str(_ptg_v))}</code>\n"
            f"• ntgcalls version: <code>{_html.escape(str(_ntg_v))}</code>\n"
            f"• ffmpeg: <code>{_ff}</code>\n"
            f"• ویس‌چت گروه: <code>{_vc}</code>\n"
            f"• پلی‌لیست: <code>{_state}</code>\n"
            f"• خطای آخر: <code>{_html.escape(str(_err))[:300]}</code>\n\n"
            "اگر ویس‌چت گروه «no active voice chat» است، ابتدا در گروه یک ویس‌چت بساز.\n"
            "اگر py-tgcalls FAILED است، پکیج نصب نشده یا با این نسخهٔ پایتون ناسازگار است."
        )
        try:
            await event.edit(txt, parse_mode="html")
        except Exception:
            await event.edit(txt)

    @client.on(events.CallbackQuery(pattern=rb"^vp_"))
    async def on_callback(event):
        uid = event.sender_id
        data = event.data.decode("utf-8") if isinstance(event.data, bytes) else str(event.data)
        pl = PLAYLISTS.get(uid)
        if not pl:
            await event.answer("پلی‌لیستی وجود ندارد.", alert=True)
            return
        app = CALLS.get(uid)
        chat_id = pl.get("chat_id")
        try:
            if data == "vp_pause":
                if not pl.get("playing"):
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                    return
                if app and chat_id:
                    try:
                        await app.pause(chat_id)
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
                if app and chat_id:
                    try:
                        await app.resume(chat_id)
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
