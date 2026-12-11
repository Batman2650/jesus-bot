"""Live panel image: template + dynamic variables, auto-refreshed every 60s.

The operator supplies a static template at `assets/panel_live.(jpg|png)`.
Values are drawn on top at fixed zone positions. Editing uses
`bot.edit_message_media`, which works because the live panel is a *regular*
bot photo message (not an inline message), so its message_id is stable.
"""
import asyncio
import io
import logging
import os
import time
from datetime import datetime
from pathlib import Path

import pytz
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("live_panel")

LIVE_TASKS = {}     # user_id -> asyncio.Task
LIVE_MESSAGES = {}  # user_id -> (chat_id, message_id)
_LIVE_TEMPLATE_CACHE = None

def invalidate_live_template():
    global _LIVE_TEMPLATE_CACHE
    _LIVE_TEMPLATE_CACHE = None

# Zones are fractions (0..1) of image width/height.
# name -> {x, y, size, color, anchor, label}
# anchor follows PIL semantics: "mm" = middle/middle.
DEFAULT_ZONES = {
    "clock":     {"x": 0.77, "y": 0.15, "size": 0.080, "color": (255, 230, 150), "anchor": "mm"},
    "date_sh":   {"x": 0.77, "y": 0.26, "size": 0.050, "color": (255, 230, 150), "anchor": "mm"},
    "date_mi":   {"x": 0.77, "y": 0.37, "size": 0.050, "color": (255, 230, 150), "anchor": "mm"},
    "selfstate": {"x": 0.79, "y": 0.55, "size": 0.060, "color": (100, 255, 100), "anchor": "mm"},
    "remain":    {"x": 0.77, "y": 0.65, "size": 0.050, "color": (255, 230, 150), "anchor": "mm"},
    "yaqoot":    {"x": 0.77, "y": 0.78, "size": 0.080, "color": (255, 230, 150), "anchor": "mm"},
}

_FONT_CANDIDATES = [
    "assets/fonts/DejaVuSans-Bold.ttf",
    "assets/fonts/Vazirmatn-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _font(size):
    for p in _FONT_CANDIDATES:
        try:
            if os.path.isfile(p):
                return ImageFont.truetype(p, size)
        except Exception:
            continue
    try:
        return ImageFont.truetype("arial.ttf", size)
    except Exception:
        return ImageFont.load_default()


def _downscale(img, max_side=1024):
    W, H = img.size
    if max(W, H) <= max_side:
        return img
    ratio = max_side / max(W, H)
    new_size = (max(1, int(W * ratio)), max(1, int(H * ratio)))
    return img.resize(new_size, Image.LANCZOS)

async def _load_template_async():
    global _LIVE_TEMPLATE_CACHE
    if _LIVE_TEMPLATE_CACHE:
        return _LIVE_TEMPLATE_CACHE
    img = None
    from bot.database import get_live_template
    try:
        b64 = await get_live_template()
        if b64:
            import base64
            data = base64.b64decode(b64)
            img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception as e:
        log.warning(f"Failed to load live template from DB: {e}")
    if img is None:
        base = Path(__file__).resolve().parent.parent / "assets"
        for name in ("panel_live.jpg", "panel_live.jpeg", "panel_live.png"):
            p = base / name
            if p.is_file():
                try:
                    img = Image.open(str(p)).convert("RGB")
                    break
                except Exception:
                    continue
    if img is None:
        img = _draw_default_template()
    img = _downscale(img, max_side=1024)
    _LIVE_TEMPLATE_CACHE = img
    return _LIVE_TEMPLATE_CACHE


def _draw_default_template(w=1280, h=720):
    img = Image.new("RGB", (w, h), (8, 8, 22))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=(int(10 + 8*(1-t)), int(8 + 4*(1-t)), int(30 + 40*(1-t))))
    cx, cy, R = int(w*0.20), int(h*0.63), int(min(w, h)*0.20)
    d.ellipse((cx-R, cy-R, cx+R, cy+R), outline=(160, 90, 255), width=4)
    d.ellipse((cx-R-6, cy-R-6, cx+R+6, cy+R+6), outline=(90, 165, 255), width=2)
    d.rectangle((int(w*0.60), int(h*0.08), int(w*0.92), int(h*0.34)), outline=(120, 80, 220), width=3)
    d.rectangle((int(w*0.60), int(h*0.50), int(w*0.92), int(h*0.72)), outline=(120, 80, 220), width=3)
    return img


async def _render(user_id):
    """Compose the live panel image with fresh values for this user."""
    from bot.database import get_yaqoot, get_user, get_ocean_active
    try:
        bal = int(await get_yaqoot(user_id) or 0)
    except Exception:
        bal = 0
    try:
        row = await get_user(user_id)
        rd = dict(row) if row else {}
        is_active = bool(rd.get("is_active"))
    except Exception:
        is_active = False
    try:
        ocean_on = bool(await get_ocean_active(user_id))
    except Exception:
        ocean_on = False

    now = datetime.now(pytz.utc).astimezone(pytz.timezone("Asia/Tehran"))
    clock = now.strftime("%H:%M")
    date_mi = now.strftime("%Y/%m/%d")
    try:
        from persiantools.jdatetime import JalaliDate
        date_sh = JalaliDate(now).strftime("%Y/%m/%d")
    except Exception:
        date_sh = date_mi

    total_secs = bal * 1800
    days = total_secs // 86400
    hours = (total_secs % 86400) // 3600
    mins = (total_secs % 3600) // 60
    remain = f"{days}d {hours:02d}:{mins:02d}"

    values = {
        "clock": clock,
        "date_sh": date_sh,
        "date_mi": date_mi,
        "yaqoot": f"{bal:,}",
        "selfstate": ("ONLINE" if is_active else "OFFLINE"),
        "remain": remain,
    }

    base_tmpl = await _load_template_async()
    tmpl = base_tmpl.copy()
    W, H = tmpl.size
    d = ImageDraw.Draw(tmpl)
    for name, z in DEFAULT_ZONES.items():
        txt = values.get(name)
        if txt is None:
            continue
        size = max(10, int(min(W, H) * z["size"]))
        font = _font(size)
        x, y = int(W * z["x"]), int(H * z["y"])
        try:
            d.text((x, y), str(txt), font=font, fill=z["color"], anchor=z["anchor"])
        except TypeError:
            d.text((x, y), str(txt), font=font, fill=z["color"])
    out = io.BytesIO()
    tmpl.save(out, format="JPEG", quality=75, optimize=True)
    return out.getvalue()


async def _loop(user_id, chat_id, message_id):
    from bot.main import bot
    from aiogram.types import InputMediaPhoto, BufferedInputFile
    log.info(f"live panel loop start uid={user_id} chat={chat_id} msg={message_id}")
    while True:
        try:
            await asyncio.sleep(60)
            data = await _render(user_id)
            media = InputMediaPhoto(media=BufferedInputFile(data, filename="panel.jpg"))
            await bot.edit_message_media(chat_id=chat_id, message_id=message_id, media=media)
        except asyncio.CancelledError:
            log.info(f"live panel loop cancelled uid={user_id}")
            return
        except Exception as e:
            log.warning(f"live panel loop error uid={user_id}: {type(e).__name__}: {e}")
            await asyncio.sleep(15)


async def start_live(user_id, chat_id=None, inline_message_id=None):
    from bot.main import bot
    from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, InlineKeyboardButton, InputMediaPhoto
    data = await _render(user_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 بروزرسانی فوری", callback_data=f"live_refresh:{user_id}")],
        [InlineKeyboardButton(text="❌ بستن پنل زنده", callback_data=f"live_close:{user_id}")],
    ])
    media = InputMediaPhoto(media=BufferedInputFile(data, filename="panel.jpg"), caption="📸 <b>پنل زنده</b> — هر ۶۰ ثانیه خودکار بروزرسانی می‌شود.", parse_mode="HTML")
    
    if inline_message_id:
        await bot.edit_message_media(inline_message_id=inline_message_id, media=media, reply_markup=kb)
        LIVE_MESSAGES[user_id] = ("inline", inline_message_id)
        stop_live(user_id)
        LIVE_TASKS[user_id] = asyncio.create_task(_loop_inline(user_id, inline_message_id))
        return inline_message_id
    else:
        msg = await bot.send_photo(
            chat_id, media.media, caption=media.caption, parse_mode=media.parse_mode, reply_markup=kb
        )
        LIVE_MESSAGES[user_id] = (chat_id, msg.message_id)
        stop_live(user_id)
        LIVE_TASKS[user_id] = asyncio.create_task(_loop(user_id, chat_id, msg.message_id))
        return msg.message_id

async def _loop_inline(user_id, inline_message_id):
    from bot.main import bot
    from aiogram.types import InputMediaPhoto, BufferedInputFile, InlineKeyboardMarkup, InlineKeyboardButton
    log.info(f"live panel inline loop start uid={user_id} msg={inline_message_id}")
    while True:
        try:
            await asyncio.sleep(60)
            data = await _render(user_id)
            media = InputMediaPhoto(media=BufferedInputFile(data, filename="panel.jpg"))
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 بروزرسانی فوری", callback_data=f"live_refresh:{user_id}", style="primary")],
                [InlineKeyboardButton(text="❌ بستن پنل زنده", callback_data=f"live_close:{user_id}", style="danger")],
            ])
            await bot.edit_message_media(inline_message_id=inline_message_id, media=media, reply_markup=kb)
        except asyncio.CancelledError:
            log.info(f"live panel inline loop cancelled uid={user_id}")
            return
        except Exception as e:
            log.warning(f"live panel inline loop error uid={user_id}: {type(e).__name__}: {e}")
            await asyncio.sleep(15)


def stop_live(user_id):
    LIVE_MESSAGES.pop(user_id, None)
    t = LIVE_TASKS.pop(user_id, None)
    if t and not t.done():
        t.cancel()


async def refresh_once(user_id, inline_message_id=None):
    """Render once and push to the current live message (if any)."""
    from bot.main import bot
    from aiogram.types import InputMediaPhoto, BufferedInputFile, InlineKeyboardMarkup, InlineKeyboardButton
    data = await _render(user_id)
    media = InputMediaPhoto(media=BufferedInputFile(data, filename="panel.jpg"))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 بروزرسانی فوری", callback_data=f"live_refresh:{user_id}", style="primary")],
        [InlineKeyboardButton(text="❌ بستن پنل زنده", callback_data=f"live_close:{user_id}", style="danger")],
    ])
    if inline_message_id:
        await bot.edit_message_media(inline_message_id=inline_message_id, media=media, reply_markup=kb)
        return True
    loc = LIVE_MESSAGES.get(user_id)
    if not loc:
        return False
    chat_id, message_id = loc
    await bot.edit_message_media(chat_id=chat_id, message_id=message_id, media=media, reply_markup=kb)
    return True
