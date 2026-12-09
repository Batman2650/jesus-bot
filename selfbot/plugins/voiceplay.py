"""VoicePlay plugin: play audio/video in Telegram voice chats (group calls).

Commands:
- .پخش اهنگ  → reply to audio/voice/file message; adds to playlist and plays in voice chat
- .پخش ویدیو → reply to video message; plays in voice chat (with quality selector)

Controls:
- Inline panel with ⏮ ⏸ ▶️ ⏹ ⏭ buttons
- Quality selector for video (🎬)

Requires: pytgcalls (for actual voice-call streaming) and FFmpeg.
"""
import asyncio
import logging
import os
from telethon import events
from telethon.tl.custom import Button

from selfbot.config import config

log = logging.getLogger("selfbot.voiceplay")
SIG = "🎧 Jesus Self | پخش مدیا"

# Try import pytgcalls — if unavailable, feature degrades gracefully.
HAS_PYTGCALLS = False
MediaStream = None
AudioQuality = None
VideoQuality = None
PyTgCalls = None

try:
    from pytgcalls import PyTgCalls  # type: ignore
    try:
        from pytgcalls.types import MediaStream  # type: ignore
        from pytgcalls.types import AudioQuality, VideoQuality  # type: ignore
    except Exception:
        # older pytgcalls versions
        from pytgcalls.types.input_stream import InputAudioStream  # type: ignore
    HAS_PYTGCALLS = True
    log.info("pytgcalls available for voice-call playback")
except Exception as e:
    log.warning(f"pytgcalls not available ({e}); voice-call streaming disabled")

# uid -> {"chat_id": int, "tracks": [{"kind": "audio"/"video", "msg": msg, "title": str, "path": str}], "current": int, "playing": bool, "paused": bool, "quality": str, "panel_id": int}
PLAYLISTS = {}
# uid -> PyTgCalls instance
CALL_CLIENTS = {}

_QUALITY_MAP_AUDIO = {
    "high": 48000,
    "medium": 32000,
    "low": 24000,
    "min": 16000,
}
_QUALITY_MAP_VIDEO = {
    "high": {"width": 1280, "height": 720, "fps": 30, "bitrate": 1500},
    "medium": {"width": 854, "height": 480, "fps": 25, "bitrate": 800},
    "low": {"width": 480, "height": 360, "fps": 20, "bitrate": 400},
    "min": {"width": 320, "height": 240, "fps": 15, "bitrate": 200},
}


def _fmt_dur(sec):
    try:
        sec = int(sec)
    except Exception:
        return "--:--"
    return f"{sec // 60:02d}:{sec % 60:02d}"


async def _get_or_create_call_client(client, uid):
    if not HAS_PYTGCALLS or PyTgCalls is None:
        return None
    if uid in CALL_CLIENTS:
        return CALL_CLIENTS[uid]
    try:
        call = PyTgCalls(client)
        await call.start()
        CALL_CLIENTS[uid] = call
        return call
    except Exception as e:
        log.warning(f"[voiceplay] cannot init PyTgCalls: {e}")
        return None


async def _build_panel(uid):
    pl = PLAYLISTS.get(uid)
    if not pl:
        text = f"🎧 <b>پلی لیست خالی است.</b>\n\nبرای افزودن، روی یک آهنگ یا ویدیو ریپلای کن و <code>.پخش اهنگ</code> یا <code>.پخش ویدیو</code> را بزن.\n\n{SIG}"
        kb = None
        return text, kb
    tracks = pl["tracks"]
    idx = pl.get("current", 0)
    cur = tracks[idx] if 0 <= idx < len(tracks) else None
    playing = pl.get("playing", False)
    paused = pl.get("paused", False)
    status = "▶️ در حال پخش" if playing and not paused else ("⏸️ متوقف شده" if playing else "⏹️ آماده")
    lines = [
        f"🎧 <b>پلی لیست</b> — <i>{len(tracks)} آیتم</i>",
        f"وضعیت: {status}",
        f"کیفیت: <b>{pl.get('quality', 'medium')}</b>",
        "",
        "<b>📃 لیست:</b>",
    ]
    for i, t in enumerate(tracks):
        mark = "▶️" if i == idx else ("▫️" if t["kind"] == "audio" else "🎬")
        dur = _fmt_dur(t.get("duration"))
        lines.append(f"{mark} <code>{i+1:02d}</code> — {t.get('title', 'Untitled')} <i>({dur})</i>")
    text = "\n".join(lines)
    rows = [
        [
            Button.inline("⏮", data=f"vp_prev"),
            Button.inline("⏸", data=f"vp_pause"),
            Button.inline("▶️", data=f"vp_resume"),
            Button.inline("⏹", data=f"vp_stop"),
            Button.inline("⏭", data=f"vp_next"),
        ],
    ]
    if cur and cur["kind"] == "video":
        rows.append([
            Button.inline("🎬 کیفیت", data="vp_quality"),
            Button.inline("⏪ ۱۰ ثانیه", data="vp_seek_back"),
            Button.inline("⏩ ۱۰ ثانیه", data="vp_seek_fwd"),
        ])
    rows.append([Button.inline("🔄 بروزرسانی", data="vp_refresh")])
    kb = rows
    return text, kb


async def _edit_panel(client, uid):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return
    text, kb = await _build_panel(uid)
    try:
        await client.edit_message(pl["chat_id"], pl["panel_id"], text, buttons=kb, parse_mode="html")
    except Exception as e:
        log.debug(f"[voiceplay] edit panel failed: {e}")


async def _play_current(client, uid):
    pl = PLAYLISTS.get(uid)
    if not pl or not pl["tracks"]:
        return
    idx = pl.get("current", 0)
    if not (0 <= idx < len(pl["tracks"])):
        return
    track = pl["tracks"][idx]
    call = await _get_or_create_call_client(client, uid)
    if not call:
        log.info(f"[voiceplay] pytgcalls unavailable; cannot play uid={uid}")
        pl["playing"] = False
        await _edit_panel(client, uid)
        return
    try:
        # For pytgcalls v2+
        if MediaStream is not None:
            if track["kind"] == "audio":
                media = MediaStream(track["path"])
            else:
                media = MediaStream(track["path"], video_flags=MediaStream.Flags.IGNORE if False else 0)
            await call.play(pl["chat_id"], media)
        else:
            # older versions
            from pytgcalls.types.input_stream import InputStream, InputAudioStream, InputVideoStream
            if track["kind"] == "audio":
                await call.join_group_call(pl["chat_id"], InputStream(InputAudioStream(track["path"])))
            else:
                await call.join_group_call(pl["chat_id"], InputStream(InputAudioStream(track["path"]), InputVideoStream(track["path"])))
        pl["playing"] = True
        pl["paused"] = False
        log.info(f"[voiceplay] playing uid={uid} track='{track.get('title')}'")
    except Exception as e:
        log.warning(f"[voiceplay] play failed: {e}")
        pl["playing"] = False
    await _edit_panel(client, uid)


async def _stop_play(client, uid):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return
    call = CALL_CLIENTS.get(uid)
    if call:
        try:
            await call.leave_group_call(pl["chat_id"])
        except Exception:
            pass
    pl["playing"] = False
    pl["paused"] = False
    await _edit_panel(client, uid)


def _guess_title(msg, kind):
    """Try to infer a reasonable title from message metadata."""
    try:
        if kind == "audio" and getattr(msg, "audio", None):
            a = msg.audio
            parts = []
            if getattr(a, "performer", None):
                parts.append(a.performer)
            if getattr(a, "title", None):
                parts.append(a.title)
            if parts:
                return " – ".join(parts)
        if kind == "video" and getattr(msg, "video", None):
            fn = getattr(msg.video, "attributes", None)
            return getattr(msg, "text", None) or "ویدیو"
        if getattr(msg, "file", None) and getattr(msg.file, "name", None):
            return msg.file.name
    except Exception:
        pass
    return "(بدون نام)"


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)

    async def _prepare_track(event, kind):
        uid = event.sender_id
        try:
            if not event.is_reply:
                await event.edit("❌ باید روی یک پیام (آهنگ/ویدیو/فایل) ریپلای کنی و بعد دستور را بزنی.")
                return
            replied = await event.get_reply_message()
            if not replied or not (replied.media or replied.document):
                await event.edit("❌ پیام ریپلای‌شده شامل مدیا نیست.")
                return
            if kind == "audio" and not (replied.audio or replied.voice or replied.document):
                await event.edit("❌ این پیام فایل صوتی ندارد.")
                return
            if kind == "video" and not (replied.video or replied.document):
                await event.edit("❌ این پیام ویدیو ندارد.")
                return

            await event.edit("⏳ در حال دانلود مدیا...")
            path = await client.download_media(replied, file=f"/tmp/vp_{uid}_{replied.id}")
            if not path:
                await event.edit("❌ دانلود مدیا ناموفق بود.")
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
                "msg_id": replied.id,
                "title": _guess_title(replied, kind),
                "path": path,
                "duration": duration,
            }

            pl = PLAYLISTS.get(uid)
            if not pl or pl.get("chat_id") != event.chat_id:
                pl = {
                    "chat_id": event.chat_id,
                    "tracks": [],
                    "current": 0,
                    "playing": False,
                    "paused": False,
                    "quality": "medium",
                    "panel_id": None,
                }
                PLAYLISTS[uid] = pl
            pl["tracks"].append(track)
            pl["current"] = len(pl["tracks"]) - 1

            # Send or update the panel
            text, kb = await _build_panel(uid)
            if pl.get("panel_id"):
                try:
                    await client.edit_message(pl["chat_id"], pl["panel_id"], text, buttons=kb, parse_mode="html")
                except Exception:
                    msg = await client.send_message(pl["chat_id"], text, buttons=kb, parse_mode="html")
                    pl["panel_id"] = msg.id
            else:
                msg = await client.send_message(pl["chat_id"], text, buttons=kb, parse_mode="html")
                pl["panel_id"] = msg.id

            # Auto-start playback of the new track
            await _play_current(client, uid)
        except Exception as e:
            log.warning(f"[voiceplay] prepare_track err: {e}")
            try:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پخش اهنگ$"))
    async def cmd_play_audio(event: events.NewMessage.Event) -> None:
        await _prepare_track(event, "audio")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پخش ویدیو$"))
    async def cmd_play_video(event: events.NewMessage.Event) -> None:
        await _prepare_track(event, "video")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پخش توقف$"))
    async def cmd_stop(event: events.NewMessage.Event) -> None:
        uid = event.sender_id
        await _stop_play(client, uid)
        try:
            await event.edit("⏹ پخش متوقف شد.")
        except Exception:
            pass

    @client.on(events.CallbackQuery(pattern=rb"^vp_"))
    async def on_panel_action(event: events.CallbackQuery.Event) -> None:
        uid = event.sender_id
        data = event.data.decode("utf-8") if isinstance(event.data, bytes) else str(event.data)
        pl = PLAYLISTS.get(uid)
        if not pl:
            await event.answer("پلی لیستی موجود نیست.", alert=True)
            return
        call = CALL_CLIENTS.get(uid)
        try:
            if data == "vp_pause":
                if call and pl.get("playing"):
                    try:
                        await call.pause_stream(pl["chat_id"])
                    except Exception:
                        pass
                    pl["paused"] = True
                    await event.answer("⏸ متوقف شد")
                    await _edit_panel(client, uid)
                else:
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                return

            if data == "vp_resume":
                if call and pl.get("playing"):
                    try:
                        await call.resume_stream(pl["chat_id"])
                    except Exception:
                        pass
                    pl["paused"] = False
                    await event.answer("▶️ ادامه پخش")
                    await _edit_panel(client, uid)
                else:
                    await event.answer("چیزی برای ادامه دادن نیست.", alert=True)
                return

            if data == "vp_stop":
                await _stop_play(client, uid)
                await event.answer("⏹ متوقف شد")
                return

            if data == "vp_next":
                if not pl["tracks"]:
                    await event.answer("لیست خالی است.")
                    return
                pl["current"] = (pl.get("current", 0) + 1) % len(pl["tracks"])
                await event.answer("⏭ آهنگ بعدی")
                await _play_current(client, uid)
                return

            if data == "vp_prev":
                if not pl["tracks"]:
                    await event.answer("لیست خالی است.")
                    return
                pl["current"] = (pl.get("current", 0) - 1) % len(pl["tracks"])
                await event.answer("⏮ آهنگ قبلی")
                await _play_current(client, uid)
                return

            if data == "vp_quality":
                # Cycle through qualities: medium -> high -> low -> min -> medium
                order = ["medium", "high", "low", "min"]
                cur = pl.get("quality", "medium")
                try:
                    idx = order.index(cur)
                except ValueError:
                    idx = 0
                nxt = order[(idx + 1) % len(order)]
                pl["quality"] = nxt
                await event.answer(f"🎬 کیفیت: {nxt}")
                await _edit_panel(client, uid)
                return

            if data == "vp_seek_fwd":
                if call and pl.get("playing"):
                    try:
                        # pytgcalls seek API (supported on some versions)
                        await call.change_stream(pl["chat_id"], MediaStream(pl["tracks"][pl["current"]]["path"], ffmpeg_parameters="-ss 10"))
                        await event.answer("⏩ ۱۰ ثانیه جلو")
                    except Exception as e:
                        await event.answer("پرش پشتیبانی نمی‌شود.", alert=True)
                else:
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                return

            if data == "vp_seek_back":
                if call and pl.get("playing"):
                    try:
                        await call.change_stream(pl["chat_id"], MediaStream(pl["tracks"][pl["current"]]["path"], ffmpeg_parameters="-ss 0"))
                        await event.answer("⏪ ۱۰ ثانیه عقب")
                    except Exception:
                        await event.answer("پرش پشتیبانی نمی‌شود.", alert=True)
                else:
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                return

            if data == "vp_refresh":
                await event.answer("🔄")
                await _edit_panel(client, uid)
                return
        except Exception as e:
            log.warning(f"[voiceplay] callback err: {e}")
            try:
                await event.answer(f"خطا: {e}", alert=True)
            except Exception:
                pass
