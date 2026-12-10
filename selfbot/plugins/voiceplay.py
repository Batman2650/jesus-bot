"""VoicePlay: play audio/video in Telegram voice chats (group calls).

Commands:
- .پخش اهنگ / .پخش آهنگ → reply to audio; queue and play in voice chat
- .پخش ویدیو            → reply to video; queue and play in voice chat
- .توقف پخش             → stop playback and leave the call

Behavior:
- First track starts playing immediately. Subsequent tracks are queued.
- When you press ⏭ (skip), the currently-playing track is REMOVED from queue.
- Quality selector is available ONLY for video tracks.
"""

import asyncio
import logging
import os

from telethon import events
from telethon.tl.custom import Button

from selfbot.config import config

log = logging.getLogger("selfbot.voiceplay")
SIG = "🎧 Jesus Self | پخش مدیا"

# ---- Optional pytgcalls ----
HAS_PYTGCALLS = False
MediaStream = None
VideoQuality = None
PyTgCalls = None

try:
    from pytgcalls import PyTgCalls  # type: ignore
    from pytgcalls.types import MediaStream  # type: ignore
    try:
        from pytgcalls.types import VideoQuality  # type: ignore
    except ImportError:
        from pytgcalls.types.raw import VideoQuality  # type: ignore
    HAS_PYTGCALLS = True
    log.info("pytgcalls ready")
except Exception as e:
    log.warning(f"pytgcalls not available: {e}")

PLAYLISTS = {}      # uid -> dict
CALL_CLIENTS = {}   # uid -> PyTgCalls

# Video quality presets (cycles through these)
_VQ_MAP = {}
if VideoQuality is not None:
    for name, attr in [("1080p", "HD_1080p"), ("720p", "HD_720p"), ("480p", "SD_480p"), ("360p", "SD_360p")]:
        try:
            _VQ_MAP[name] = getattr(VideoQuality, attr)
        except Exception:
            pass
_VQ_CYCLE = ["480p", "720p", "1080p", "360p"]


def _fmt_dur(sec):
    try:
        sec = int(sec)
    except Exception:
        return "--:--"
    return f"{sec // 60:02d}:{sec % 60:02d}"


async def _get_call_client(client, uid):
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


def _build_ui(uid):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return (
            "🎧 <b>پلی‌لیست خالی است</b>\n\n"
            "برای افزودن، روی یک فایل صوتی/ویدیو ریپلای کن و بزن:\n"
            "• <code>.پخش اهنگ</code> برای موسیقی\n"
            "• <code>.پخش ویدیو</code> برای ویدیو\n\n"
            f"<i>{SIG}</i>",
            None,
        )

    tracks = pl.get("tracks", [])
    current = pl.get("current", 0)
    playing = pl.get("playing", False)
    paused = pl.get("paused", False)

    if not tracks:
        state = "⏹ خالی"
    elif paused:
        state = "⏸ موقتاً متوقف"
    elif playing:
        state = "▶️ در حال پخش"
    else:
        state = "⏹ آماده"

    cur = tracks[current] if 0 <= current < len(tracks) else None
    quality = pl.get("quality", "480p")

    lines = [f"🎧 <b>پلی‌لیست</b> — {len(tracks)} آیتم | {state}", ""]
    if cur:
        icon = "🎬" if cur.get("kind") == "video" else "🎵"
        dur = _fmt_dur(cur.get("duration", 0))
        lines.append(f"{icon} <b>در حال پخش:</b> {cur.get('title', 'بدون نام')} <i>({dur})</i>")
        if cur.get("kind") == "video":
            lines.append(f"🎬 <b>کیفیت:</b> {quality}")
        lines.append("")

    if tracks:
        lines.append("<b>📃 صف پخش:</b>")
        for i, t in enumerate(tracks):
            marker = "▶️" if i == current else "•"
            icon = "🎬" if t.get("kind") == "video" else "🎵"
            lines.append(f"{marker} {icon} <code>{i+1:02d}.</code> {t.get('title', 'بدون نام')}")

    text = "\n".join(lines)

    rows = [
        [
            Button.inline("⏮", data="vp_prev"),
            Button.inline("⏸", data="vp_pause"),
            Button.inline("▶️", data="vp_resume"),
            Button.inline("⏹", data="vp_stop"),
            Button.inline("⏭", data="vp_next"),
        ],
    ]
    if cur and cur.get("kind") == "video":
        rows.append([
            Button.inline(f"🎬 کیفیت: {quality}", data="vp_quality"),
            Button.inline("⏪ ۱۰s", data="vp_seek_back"),
            Button.inline("⏩ ۱۰s", data="vp_seek_fwd"),
        ])
    rows.append([Button.inline("🔄 بروزرسانی", data="vp_refresh")])
    return text, rows


async def _refresh_panels(client, uid, event=None):
    text, rows = _build_ui(uid)
    pl = PLAYLISTS.get(uid) or {}
    panel_id = pl.get("panel_id")
    chat_id = pl.get("chat_id")
    if event is not None:
        try:
            await event.edit(text, buttons=rows, parse_mode="html")
            return
        except Exception as e:
            log.debug(f"[voiceplay] event.edit failed: {e}")
    if panel_id and chat_id:
        try:
            await client.edit_message(chat_id, panel_id, text, buttons=rows, parse_mode="html")
        except Exception as e:
            log.debug(f"[voiceplay] panel edit failed: {e}")


async def _play_current(client, uid, event=None):
    pl = PLAYLISTS.get(uid)
    if not pl or not pl["tracks"]:
        return
    cur_idx = pl.get("current", 0)
    if not (0 <= cur_idx < len(pl["tracks"])):
        return
    track = pl["tracks"][cur_idx]

    call = await _get_call_client(client, uid)
    if not call:
        pl["playing"] = False
        await _refresh_panels(client, uid, event)
        return

    try:
        path = track["path"]
        kind = track.get("kind", "audio")
        if kind == "video" and _VQ_MAP:
            vq = _VQ_MAP.get(pl.get("quality", "480p"))
            try:
                media = MediaStream(path, video_quality=vq) if vq else MediaStream(path)
            except TypeError:
                media = MediaStream(path)
        else:
            media = MediaStream(path)

        chat_id = pl["chat_id"]
        try:
            await call.play(chat_id, media)
        except AttributeError:
            await call.join_group_call(chat_id, media)

        pl["playing"] = True
        pl["paused"] = False
        log.info(f"[voiceplay] playing uid={uid} '{track.get('title')}'")
    except Exception as e:
        log.warning(f"[voiceplay] play failed: {e}")
        pl["playing"] = False
    await _refresh_panels(client, uid, event)


async def _leave_call(client, uid):
    pl = PLAYLISTS.get(uid)
    if not pl:
        return
    call = CALL_CLIENTS.get(uid)
    if call:
        try:
            try:
                await call.leave_call(pl["chat_id"])
            except AttributeError:
                await call.leave_group_call(pl["chat_id"])
        except Exception as e:
            log.debug(f"[voiceplay] leave failed: {e}")
    pl["playing"] = False
    pl["paused"] = False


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
                "msg_id": replied.id,
                "title": _guess_title(replied),
                "path": path,
                "duration": duration,
            }

            pl = PLAYLISTS.get(uid)
            chat_id = event.chat_id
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
                }
                PLAYLISTS[uid] = pl

            was_empty = not pl["tracks"]
            pl["tracks"].append(track)
            if was_empty:
                pl["current"] = 0

            # Send / update the panel
            text, rows = _build_ui(uid)
            if pl.get("panel_id"):
                try:
                    await client.edit_message(pl["chat_id"], pl["panel_id"], text, buttons=rows, parse_mode="html")
                except Exception:
                    msg = await client.send_message(pl["chat_id"], text, buttons=rows, parse_mode="html")
                    pl["panel_id"] = msg.id
            else:
                msg = await client.send_message(pl["chat_id"], text, buttons=rows, parse_mode="html")
                pl["panel_id"] = msg.id

            if was_empty or not pl.get("playing"):
                await _play_current(client, uid)

            try:
                await event.edit(f"✅ <b>{track['title']}</b> به صف اضافه شد.", parse_mode="html")
            except Exception:
                pass
        except Exception as e:
            log.warning(f"[voiceplay] prepare error: {e}")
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
        await _refresh_panels(client, uid)
        try:
            await event.edit("⏹ پخش متوقف شد.")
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
        try:
            if data == "vp_pause":
                if not pl.get("playing"):
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                    return
                call = CALL_CLIENTS.get(uid)
                if call:
                    try:
                        await call.pause(pl["chat_id"])
                    except AttributeError:
                        await call.pause_stream(pl["chat_id"])
                pl["paused"] = True
                await event.answer("⏸")
                await _refresh_panels(client, uid, event)
                return

            if data == "vp_resume":
                if not pl.get("playing"):
                    await event.answer("چیزی در حال پخش نیست.", alert=True)
                    return
                call = CALL_CLIENTS.get(uid)
                if call:
                    try:
                        await call.resume(pl["chat_id"])
                    except AttributeError:
                        await call.resume_stream(pl["chat_id"])
                pl["paused"] = False
                await event.answer("▶️")
                await _refresh_panels(client, uid, event)
                return

            if data == "vp_stop":
                pl["tracks"].clear()
                await _leave_call(client, uid)
                await event.answer("⏹ متوقف شد")
                await _refresh_panels(client, uid, event)
                return

            if data == "vp_next":
                if not pl["tracks"]:
                    await event.answer("لیست خالی است.", alert=True)
                    return
                cur = pl.get("current", 0)
                pl["tracks"].pop(cur)  # Remove the track that just played
                if not pl["tracks"]:
                    pl["current"] = 0
                    await _leave_call(client, uid)
                    await event.answer("آخرین آهنگ حذف شد")
                    await _refresh_panels(client, uid, event)
                    return
                if cur >= len(pl["tracks"]):
                    cur = 0
                pl["current"] = cur
                await event.answer("⏭")
                await _play_current(client, uid, event)
                return

            if data == "vp_prev":
                if not pl["tracks"]:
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
                idx = _VQ_CYCLE.index(pl.get("quality", "480p"))
                pl["quality"] = _VQ_CYCLE[(idx + 1) % len(_VQ_CYCLE)]
                await event.answer(f"🎬 {pl['quality']}")
                await _play_current(client, uid, event)
                return

            if data == "vp_seek_fwd":
                cur = pl.get("current", 0)
                track = pl["tracks"][cur] if 0 <= cur < len(pl["tracks"]) else None
                if not track or track.get("kind") != "video":
                    await event.answer("پرش فقط برای ویدیو", alert=True)
                    return
                call = CALL_CLIENTS.get(uid)
                if call:
                    try:
                        await call.change_stream(pl["chat_id"], MediaStream(track["path"], ffmpeg_parameters="-ss 10"))
                        await event.answer("⏩")
                    except Exception:
                        await event.answer("پشتیبانی نمی‌شود.", alert=True)
                return

            if data == "vp_seek_back":
                cur = pl.get("current", 0)
                track = pl["tracks"][cur] if 0 <= cur < len(pl["tracks"]) else None
                if not track or track.get("kind") != "video":
                    await event.answer("پرش فقط برای ویدیو", alert=True)
                    return
                call = CALL_CLIENTS.get(uid)
                if call:
                    try:
                        await call.change_stream(pl["chat_id"], MediaStream(track["path"]))
                        await event.answer("⏪")
                    except Exception:
                        await event.answer("پشتیبانی نمی‌شود.", alert=True)
                return

            if data == "vp_refresh":
                await event.answer("🔄")
                await _refresh_panels(client, uid, event)
                return
        except Exception as e:
            log.warning(f"[voiceplay] cb error: {e}")
            try:
                await event.answer(f"خطا: {e}", alert=True)
            except Exception:
                pass
