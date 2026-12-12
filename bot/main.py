"""ربات مدیریت (Management Bot) - Jesus Self"""
import asyncio
import time
import logging
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, Message, ForceReply, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InlineQuery, InlineQueryResultArticle, InputTextMessageContent
import hashlib
import datetime
import pytz
from datetime import datetime
from persiantools.jdatetime import JalaliDate
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InlineQuery, InlineQueryResultArticle, InputTextMessageContent, InlineQueryResultPhoto
from aiogram import F
from bot.database import add_user, get_user, set_user_phone, save_session, get_yaqoot, add_yaqoot, get_all_active_users, deduct_yaqoot, deactivate_user, set_user_active
from bot.login import send_code, verify_code, verify_password

import os as _os
BOT_TOKEN = _os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set in environment variables.")

logging.basicConfig(level=logging.INFO)

NL = "\n"

# Build aiogram session with optional proxy (needed in Iran)
from aiogram.client.session.aiohttp import AiohttpSession as _AioSession
from aiogram.client.telegram import TelegramAPIServer as _TAS
_tg_proxy = _os.getenv("TG_PROXY", "").strip() or None
if _tg_proxy and "t.me/proxy" in _tg_proxy:
    logging.warning("[BOT] MTProxy link detected in TG_PROXY. aiohttp doesn't support MTProxy, ignoring for management bot.")
    _tg_proxy = None
elif _tg_proxy and not any(_tg_proxy.startswith(s) for s in ["http://", "https://", "socks5://", "socks4://"]):
    logging.warning(f"[BOT] Unsupported proxy scheme in TG_PROXY: {_tg_proxy}. Ignoring.")
    _tg_proxy = None

if _tg_proxy:
    try:
        _ai_session = _AioSession(proxy=_tg_proxy, timeout=60)
        bot = Bot(token=BOT_TOKEN, session=_ai_session)
        logging.info(f"Management bot using proxy: {_tg_proxy}")
    except Exception as e:
        logging.error(f"[BOT] Failed to init proxy session: {e}. Falling back to direct.")
        bot = Bot(token=BOT_TOKEN)
else:
    bot = Bot(token=BOT_TOKEN)

dp = Dispatcher()


async def _edit_panel(callback, text, kb=None, parse_mode="HTML"):
    """Edit an inline-query panel message safely. Inline messages MUST use inline_message_id."""
    kb = _apply_glass_styles(kb)
    try:
        if getattr(callback, "inline_message_id", None):
            await callback.bot.edit_message_text(
                inline_message_id=callback.inline_message_id,
                text=text, reply_markup=kb, parse_mode=parse_mode,
            )
            return
        if callback.message:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode=parse_mode)
            return
        raise RuntimeError("no message reference available")
    except Exception as e:
        msg = str(e).lower()
        if "message is not modified" in msg:
            return
        raise


# آیدی عددی ادمین (خودت) رو اینجا بذار تا پیام لاگین رو برات بفرسته
# برای پیدا کردن آیدی خودت میتونی از ربات @userinfobot استفاده کنی
ADMIN_ID = int(_os.getenv("ADMIN_ID", "0"))
MAINTENANCE_MODE = False

USER_STATES = {}
CLIENTS = {}
TEMP_CODES = {}


# Feature toggles (shared with selfbot plugins)
CALC_ENABLED = {"on": True}
TRANS_ENABLED = {"on": True}
GUARDIAN = {
    "deleted": True,
    "selfdestruct": True,
    "edited": True,
}

MAIN_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="✨ ساخت سلف"), KeyboardButton(text="👤 حساب کاربری")],
        [KeyboardButton(text="⚙️ مدیریت سلف")],
        [KeyboardButton(text="📚 راهنما")]
    ],
    resize_keyboard=True
)

CANCEL_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="❌ انصراف")]],
    resize_keyboard=True
)

BACK_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="🔙 بازگشت به منوی اصلی")]],
    resize_keyboard=True
)

PHONE_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📱 ارسال شماره من", request_contact=True)],
        [KeyboardButton(text="❌ انصراف")],
    ],
    resize_keyboard=True,
    one_time_keyboard=True,
)


def _is_waiting_phone(message: Message) -> bool:
    try:
        return USER_STATES.get(message.from_user.id) == "WAITING_PHONE"
    except Exception:
        return False


def _is_waiting_password(message: Message) -> bool:
    try:
        return USER_STATES.get(message.from_user.id) == "WAITING_PASSWORD"
    except Exception:
        return False





def _normalize_phone(raw):
    import re as _r
    s = _r.sub(r"[^\d+]", "", str(raw or ""))
    if not s:
        return None
    if s.startswith("00"):
        s = "+" + s[2:]
    elif s.startswith("+"):
        pass
    elif s.startswith("0") and len(s) >= 10:
        s = "+98" + s[1:]
    elif len(s) == 10 and s.startswith("9"):
        s = "+98" + s
    elif len(s) == 12 and s.startswith("98"):
        s = "+" + s
    else:
        s = "+" + s
    if len(s) < 8 or len(s) > 16:
        return None
    return s


def _cb(data: str, uid: int) -> str:
    return f"{data}:{uid}"


def _normalize_code(raw: str) -> str:
    s = str(raw or "").strip()
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    s = s.translate(trans)
    s = "".join(ch for ch in s if ch.isdigit())
    return s

@dp.message(F.photo, F.caption.startswith("PANEL_TEMPLATE"))
async def on_panel_template_photo(message: Message):
    """Receive a template photo pushed by a selfbot with caption:
       PANEL_TEMPLATE uid=<id> circle=<x,y,r>
    """
    text = (message.caption or "").strip()
    import re as _r, io as _io
    m = _r.search(r"uid=(\d+)", text)
    if not m:
        return
    uid = int(m.group(1))
    cm = _r.search(r"circle=([\d.,]+)", text)
    circle = cm.group(1) if cm else None
    try:
        file_id = message.photo[-1].file_id
        tg_file = await bot.get_file(file_id)
        bio = _io.BytesIO()
        await bot.download_file(tg_file.file_path, destination=bio)
        data = bio.getvalue()
    except Exception as e:
        logging.warning(f"[PANEL] download template failed: {e}")
        return
    from bot.thumb import push_template, invalidate
    push_template(data, circle or "0.17,0.5,0.37")
    invalidate()  # force fresh thumbnails for every user
    try:
        import base64 as _b64
        from bot.database import save_panel_global_template
        await save_panel_global_template(
            _b64.b64encode(data).decode("ascii"),
            circle or "0.17,0.5,0.37",
        )
    except Exception as e:
        logging.warning(f"[PANEL] persist template failed: {e}")
    logging.info(f"[PANEL] global template updated (pushed by {uid})")

@dp.message(F.photo | F.document)
async def on_live_template_photo(message: Message):
    caption = (message.caption or message.text or "").strip().lower()
    if "live_template" not in caption:
        return

    if ADMIN_ID != 0 and message.from_user.id != ADMIN_ID:
        await message.reply("⚠️ فقط ادمین (ADMIN_ID) می‌تواند قالب پنل زنده را تغییر دهد.")
        return

    import io as _io, base64 as _b64
    try:
        if message.photo:
            file_id = message.photo[-1].file_id
        elif message.document:
            file_id = message.document.file_id
        else:
            return
        tg_file = await bot.get_file(file_id)
        bio = _io.BytesIO()
        await bot.download_file(tg_file.file_path, destination=bio)
        data = bio.getvalue()
        from bot.database import save_live_template
        b64 = _b64.b64encode(data).decode("ascii")
        await save_live_template(b64)
        from bot.live_panel import invalidate_live_template
        invalidate_live_template()
        await message.reply("✅ قالب پنل زنده با موفقیت ذخیره و اعمال شد.")
    except Exception as e:
        await message.reply(f"❌ خطا در ذخیره قالب: {e}")


_THUMB_BUILDING = {}  # user_id -> asyncio.Task


def _schedule_thumb_build(user_id):
    """Kick off thumbnail generation in the background if not already running.

    Inline queries must return within a second or two, so we never block on the
    upload. The first `.پنل` after a change triggers the build; subsequent ones
    read the cached file_id and show the image instantly."""
    existing = _THUMB_BUILDING.get(user_id)
    if existing and not existing.done():
        return existing

    async def _runner():
        try:
            await _ensure_thumb_file_id(user_id)
        except Exception as e:
            logging.warning(f"[PANEL] background thumb build failed: {e}")
        finally:
            _THUMB_BUILDING.pop(user_id, None)

    task = asyncio.create_task(_runner())
    _THUMB_BUILDING[user_id] = task
    return task


async def build_thumb_bytes(user_id) -> bytes | None:
    """Compose the panel thumbnail and return JPEG bytes (or None on failure).

    Steps are logged individually so failures are easy to diagnose in Render logs.
    """
    import base64 as _b64
    import io as _io
    from bot.thumb import (
        get_template, get_avatar, set_avatar, compose_thumb, push_template,
    )
    tmpl = None
    circle = None
    # 1) Operator template from DB (survives restarts)
    try:
        from bot.database import get_panel_global_template
        tb, cir = await get_panel_global_template()
        if tb:
            tmpl = _b64.b64decode(tb)
            circle = cir
            push_template(tmpl, circle)
            logging.info("[PANEL] template loaded from DB (%d bytes, circle=%s)", len(tmpl), circle)
        else:
            logging.info("[PANEL] no operator template in DB; using built-in default")
    except Exception as e:
        logging.warning("[PANEL] DB template load failed: %s: %s", type(e).__name__, e)
    # 2) Fallback: memory/env/file/default
    if not tmpl:
        try:
            tmpl, circle = get_template()
            logging.info("[PANEL] template from fallback (%d bytes, circle=%s)", len(tmpl or b""), circle)
        except Exception as e:
            logging.error("[PANEL] template fallback failed: %s: %s", type(e).__name__, e)
            return None
    if not tmpl:
        logging.error("[PANEL] no template available; aborting")
        return None
    # 3) Avatar
    av = get_avatar(user_id)
    if not av:
        try:
            photos = await bot.get_user_profile_photos(user_id, limit=1)
            logging.info("[PANEL] uid=%s profile photos=%s", user_id, photos.total_count)
            if photos.total_count > 0:
                pid = photos.photos[0][-1].file_id
                tgf = await bot.get_file(pid)
                avio = _io.BytesIO()
                await bot.download_file(tgf.file_path, destination=avio)
                av = avio.getvalue()
                set_avatar(user_id, av)
                logging.info("[PANEL] avatar downloaded for uid=%s (%d bytes)", user_id, len(av))
        except Exception as e:
            logging.warning("[PANEL] avatar fetch failed: %s: %s", type(e).__name__, e)
    # 4) Compose
    try:
        composed = compose_thumb(tmpl, av, circle)
        logging.info("[PANEL] composed thumbnail for uid=%s (%d bytes)", user_id, len(composed))
    except Exception as e:
        logging.error("[PANEL] compose failed: %s: %s", type(e).__name__, e)
        return None
    # 5) Publish over HTTPS (preferred) and/or upload for a file_id (fallback)
    try:
        from bot.thumb import register_url_thumb, set_url_for_user
        url = register_url_thumb(user_id, composed)
        if url:
            set_url_for_user(user_id, url)
            logging.info("[PANEL] thumbnail URL ready: %s", url)
        else:
            logging.info("[PANEL] no public URL configured; relying on file_id")
    except Exception as e:
        logging.warning("[PANEL] URL registration failed: %s: %s", type(e).__name__, e)
    return composed


async def _ensure_thumb_file_id(user_id) -> str | None:
    """Build the thumbnail and upload it to Telegram to obtain a file_id.

    We ALWAYS upload (never rely on an external photo_url) because Telegram's
    servers fetch photo_url via cURL; a slow/asleep Render URL or a network
    block on Telegram's side makes the whole inline send fail with
    'Failure while fetching the webpage with cURL'."""
    from bot.thumb import cached_file_id, set_file_id, set_thumb
    fid = cached_file_id(user_id)
    if fid:
        return fid
    composed = await build_thumb_bytes(user_id)
    if not composed:
        logging.warning("[PANEL] thumb build returned no bytes for uid=%s", user_id)
        return None
    set_thumb(user_id, composed)
    # Upload to get a reusable file_id that Telegram can serve directly.
    from aiogram.types import BufferedInputFile
    targets = [user_id]
    if ADMIN_ID and ADMIN_ID not in targets:
        targets.append(ADMIN_ID)
    last_err = None
    for target in targets:
        try:
            sent = await bot.send_photo(
                chat_id=target,
                photo=BufferedInputFile(composed, filename="thumb.jpg"),
                disable_notification=True,
            )
            fid = sent.photo[-1].file_id
            set_file_id(user_id, fid)
            logging.info("[PANEL] thumb uploaded to %s (file_id ok)", target)
            try:
                await sent.delete()
            except Exception:
                pass
            return fid
        except Exception as e:
            last_err = e
            logging.warning("[PANEL] thumb upload to %s failed: %s: %s", target, type(e).__name__, e)
            continue
    logging.error("[PANEL] thumb upload error: %s", last_err)
    return None


def _btn(label, data, user_id, style="normal", color=None):
    """Build an inline button with Telegram native button colors (Bot API 9.4+).

    Native colors supported by Telegram:
    - 'primary' (or 'blue'): Blue glass button (آبی)
    - 'success' (or 'green'): Green glass button (سبز)
    - 'danger'  (or 'red'):   Red glass button (قرمز)
    """
    styles = {
        "primary": "◤▬ {label} ▬◥",
        "accent":  "✦ ▸ {label} ◂ ✦",
        "danger":  "▬▬ ❖ {label} ❖ ▬▬",
        "tab":     "◈ {label} ◈",
        "normal":  "▸ {label} ◂",
    }
    fmt = styles.get(style, styles["normal"]).format(label=label)

    color_aliases = {
        "primary": "primary",
        "blue": "primary",
        "abi": "primary",
        "آبی": "primary",
        "success": "success",
        "green": "success",
        "sabz": "success",
        "سبز": "success",
        "danger": "danger",
        "red": "danger",
        "ghermez": "danger",
        "قرمز": "danger",
    }
    chosen_color = None
    if color:
        chosen_color = color_aliases.get(str(color).lower().strip())
    elif style in ("primary", "danger", "success"):
        chosen_color = style

    kwargs = {"text": fmt, "callback_data": _cb(data, user_id)}
    if chosen_color:
        kwargs["style"] = chosen_color

    return InlineKeyboardButton(**kwargs)


# ── Glass button coloring (Bot API 9.4+ native styles) ──────────────────
# Token-based matching (never substring) so words like «personalize» or
# «guardian» do not accidentally match «on».
_GLASS_DANGER = {"close", "del", "delete", "stop", "off", "cancel", "exit", "kill",
                 "خاموش", "حذف", "بستن", "انصراف", "لغو", "توقف"}
_GLASS_SUCCESS = {"refresh", "update", "on", "save", "start", "enable", "add", "ok",
                  "روشن", "بروزرسانی", "ذخیره", "تایید", "فعال", "افزودن"}
_GLASS_PRIMARY = {"back", "home", "panel", "info", "بازگشت", "پنل"}


def _pick_glass_style(cb: str) -> str:
    """Pick a glass color (blue/green/red) from a callback_data token."""
    low = (cb or "").lower()
    tokens = {t for t in low.replace(":", "_").replace("-", "_").split("_") if t}
    if tokens & _GLASS_DANGER:
        return "danger"
    if tokens & _GLASS_SUCCESS:
        return "success"
    return "primary"


def _apply_glass_styles(kb):
    """Rebuild callback buttons so every one gets a native glass color."""
    if kb is None:
        return kb
    try:
        rows = getattr(kb, "inline_keyboard", None)
        if not rows:
            return kb
        new_rows = []
        changed = False
        for row in rows:
            new_row = []
            for b in row:
                cb = getattr(b, "callback_data", None)
                if cb and not getattr(b, "style", None):
                    try:
                        new_row.append(InlineKeyboardButton(
                            text=b.text,
                            callback_data=cb,
                            style=_pick_glass_style(cb),
                        ))
                        changed = True
                        continue
                    except Exception:
                        pass
                new_row.append(b)
            new_rows.append(new_row)
        if changed:
            try:
                return InlineKeyboardMarkup(inline_keyboard=new_rows)
            except Exception:
                return kb
    except Exception:
        pass
    return kb


def _panel_landing(user_id):
    text = (
        "╔════════════════════╗\n"
        "     ✨ **𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭** ✨\n"
        "╚════════════════════╝\n\n"
        "🌟 به پنل کنترل خوش آمدی\n"
        "🎯 روی دکمهٔ زیر بزن تا وارد شوی."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [_btn("🚀 ورود به پنل", "cat_home", user_id, style="primary", color="primary")],
        [_btn("❌ بستن پنل", "feat_close", user_id, style="danger", color="danger")],
    ])
    return text, kb


def _panel_main(user_id, balance):
    total_seconds = balance * 1800
    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    now_utc = datetime.now(pytz.utc)
    now_tehran = now_utc.astimezone(pytz.timezone('Asia/Tehran'))
    time_str = now_tehran.strftime("%H:%M:%S")
    date_miladi = now_tehran.strftime("%Y/%m/%d")
    try:
        date_shamsi = JalaliDate(now_tehran).strftime("%Y/%m/%d")
    except Exception:
        date_shamsi = date_miladi
    text = (
        "🤖 **پنل کنترل 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭**\n\n"
        f"💎 موجودی: **{balance}** یاقوت\n"
        f"⏳ معادل: **{days}** روز، **{hours}** ساعت، **{minutes}** دقیقه، **{seconds}** ثانیه\n"
        f"⏰ ساعت: `{time_str}`\n"
        f"📅 تاریخ شمسی: `{date_shamsi}` | میلادی: `{date_miladi}`\n\n"
        "✨ لطفاً یک قابلیت را از منوی زیر انتخاب کنید:"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [_btn("🎮 بازی ها", "cat_games", user_id, style="tab", color="primary"), _btn("🛠 ابزار ها", "cat_tools", user_id, style="tab", color="success")],
        [_btn("⚙️ مدیریت", "cat_manage", user_id, style="tab", color="primary"), _btn("🎨 شخصی‌ساز", "cat_personalize", user_id, style="tab", color="success")],
        [_btn("🛡 امنیت", "cat_security", user_id, style="tab", color="primary"), _btn("🎭 تقلب", "cat_cheat", user_id, style="tab", color="success")],
        [_btn("✍️ تبچی", "cat_tabchi", user_id, style="accent", color="primary")],
        [_btn("📸 پنل زنده", "cat_live_open", user_id, style="accent", color="primary")],
        [_btn("🔄 بروزرسانی", "refresh_panel", user_id, style="primary", color="success"), _btn("❌ بستن", "feat_close", user_id, style="danger", color="danger")]
    ])
    return text, kb


_LIVE_INLINE_CACHE = {}  # user_id -> (timestamp, photo_url)

@dp.inline_query()
async def inline_panel(query: InlineQuery):
    if query.query == "panel" or query.query == "پنل":
        user_id = query.from_user.id
        
        # Fallback to text article (guaranteed to work)
        try:
            balance = await asyncio.wait_for(get_yaqoot(user_id), timeout=2.0)
        except asyncio.TimeoutError:
            balance = 0
        thumb_url = None
        thumb_fid = None
        try:
            from bot.thumb import cached_file_id as _cached_fid, get_url_for_user
            thumb_url = get_url_for_user(user_id)
            thumb_fid = _cached_fid(user_id)
        except Exception as e:
            logging.debug(f"[PANEL] thumb cache read: {e}")

        # If the composed template+avatar thumbnail is not ready yet, build it
        # synchronously (with a short timeout) so the FIRST `.پنل` already
        # carries the operator's photo. Inline queries have ~10s budget.
        if not thumb_url and not thumb_fid:
            try:
                await asyncio.wait_for(_ensure_thumb_file_id(user_id), timeout=8.0)
            except Exception as e:
                logging.debug(f"[PANEL] sync thumb build failed: {e}")
            try:
                from bot.thumb import cached_file_id as _cf2, get_url_for_user as _guf2
                thumb_url = _guf2(user_id)
                thumb_fid = _cf2(user_id)
            except Exception:
                pass

        # NEVER pass an external photo_url to Telegram: its servers fetch it
        # with cURL and a slow/asleep URL breaks the inline send entirely.
        # Use only the Telegram-hosted file_id.
        safe_thumb_url = None

        text, kb = _panel_landing(user_id)

        # Strip style from buttons for inline compatibility
        clean_rows = []
        for row in kb.inline_keyboard:
            clean_row = []
            for btn in row:
                clean_row.append(InlineKeyboardButton(
                    text=btn.text,
                    callback_data=btn.callback_data if hasattr(btn, "callback_data") else None,
                    url=btn.url if hasattr(btn, "url") else None
                ))
            clean_rows.append(clean_row)
        clean_kb = InlineKeyboardMarkup(inline_keyboard=clean_rows)

        results_out = []
        # Prefer the composed PHOTO panel (template + user's avatar) so the
        # operator's configured image is actually what gets sent.
        photo_result = None
        if thumb_fid:
            try:
                photo_kwargs = {
                    "id": hashlib.md5((text + "|photo").encode()).hexdigest(),
                    "photo_file_id": thumb_fid,
                    "caption": text,
                    "parse_mode": "Markdown",
                    "reply_markup": clean_kb,
                    "title": "پنل کنترل 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭",
                    "description": "برای ارسال پنل کلیک کنید",
                }
                photo_result = InlineQueryResultPhoto(**photo_kwargs)
            except Exception as e:
                logging.debug(f"[PANEL] photo result build failed: {e}")
                photo_result = None
        if photo_result is not None:
            results_out.append(photo_result)

        # Text fallback (always available)
        article_result = InlineQueryResultArticle(
            id=hashlib.md5(text.encode()).hexdigest(),
            title="پنل کنترل 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭",
            description="برای ارسال پنل کلیک کنید",
            thumbnail_url=safe_thumb_url,
            thumbnail_file_id=(thumb_fid if not safe_thumb_url else None),
            input_message_content=InputTextMessageContent(message_text=text, parse_mode="Markdown"),
            reply_markup=clean_kb
        )
        results_out.append(article_result)

        await query.answer(results_out, cache_time=0)
    else:
        await query.answer([], cache_time=0)



@dp.message(Command("thumbdiag"))
async def cmd_thumbdiag(message: Message):
    """Admin diagnostic: report each step of the thumbnail pipeline."""
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    target = message.from_user.id
    if len(parts) >= 2:
        try:
            target = int(parts[1])
        except ValueError:
            pass
    from bot.thumb import cached_file_id
    lines = [f"🔎 Diagnostic for uid={target}"]
    try:
        fid = cached_file_id(target)
        lines.append(f"1) cached file_id: {fid or 'NONE'}")
    except Exception as e:
        lines.append(f"1) cached file_id ERROR: {e}")
    blob = await build_thumb_bytes(target)
    lines.append(f"2) composed: {len(blob) if blob else 'NONE'} bytes")
    if blob:
        try:
            from aiogram.types import BufferedInputFile
            sent = await bot.send_photo(
                chat_id=message.chat.id,
                photo=BufferedInputFile(blob, filename="thumb.jpg"),
                disable_notification=True,
                caption=f"thumbnail for uid={target}",
            )
            lines.append(f"3) uploaded file_id: {sent.photo[-1].file_id[:40]}...")
            import os as _os2
            url_base = (_os2.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
            lines.append(f"4) RENDER_EXTERNAL_URL: {url_base or 'NOT SET'}")
        except Exception as e:
            lines.append(f"3) upload ERROR: {type(e).__name__}: {e}")
    await message.answer("\n".join(lines))


@dp.callback_query(F.data.startswith("refresh_panel"))
async def refresh_inline_panel(callback: CallbackQuery):
    parts = callback.data.split(":")
    if len(parts) > 1:
        try:
            owner_id = int(parts[1])
            if callback.from_user.id != owner_id:
                await callback.answer("🚫 این پنل مخصوص شخص دیگری است.", show_alert=True)
                return
        except ValueError:
            pass
    user_id = callback.from_user.id
    balance = await get_yaqoot(user_id)
    text, kb = _panel_main(user_id, balance)
    try:
        await _edit_panel(callback, text, kb, parse_mode="Markdown")
        await callback.answer("✅ پنل بروزرسانی شد!")
    except Exception as e:
        if "message is not modified" in str(e).lower():
            await callback.answer("پنل از قبل به‌روز است.", show_alert=True)
        else:
            await callback.answer(f"❌ خطا در بروزرسانی: {e}", show_alert=True)

@dp.callback_query(F.data.startswith("cat_") | F.data.startswith("tool_") | F.data.startswith("tog_") | F.data.startswith("pers_tog:") | F.data.startswith("toggle_") | F.data.startswith("enemy_del:") | F.data.startswith("curse_list") | F.data.startswith("back_to_panel") | F.data.startswith("cat_home") | F.data.startswith("feat_close") | F.data.startswith("feat_status"))
async def process_inline_panel_callback(callback: CallbackQuery):
    data_str = callback.data
    # ---- Panel ownership guard (extract owner from callback_data) ----
    if ":" in data_str:
        parts = data_str.split(":")
        try:
            owner_id = int(parts[-1])
            real_data = ":".join(parts[:-1])
        except ValueError:
            owner_id = None
            real_data = data_str
        if owner_id and callback.from_user.id != owner_id:
            try:
                await callback.answer("🚫 این پنل مخصوص شخص دیگری است.", show_alert=True)
            except Exception:
                pass
            return
        data_str = real_data

    if data_str == "cat_home":
        from bot.database import get_yaqoot as _gy
        balance = await _gy(callback.from_user.id)
        text, kb = _panel_main(callback.from_user.id, balance)
        try:
            await _edit_panel(callback, text, kb, parse_mode="Markdown")
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_tabchi":
        from bot.database import get_tabchi_active, get_tabchi_text, get_tabchi_interval, get_tabchi_target_title
        try:
            _tb = await get_tabchi_active(callback.from_user.id)
            _tbi = await get_tabchi_interval(callback.from_user.id) or "تنظیم نشده"
            _tbt = await get_tabchi_target_title(callback.from_user.id)
            _tbtx = await get_tabchi_text(callback.from_user.id) or "تنظیم نشده"
            from bot.database import get_tabchi_banner as _gtb, get_tabchi_targets as _gtt
            _has_banner = await _gtb(callback.from_user.id) is not None
            _targets_list = await _gtt(callback.from_user.id)
            _n_targets = len(_targets_list)
        except Exception:
            _tb, _tbi, _tbt, _tbtx = False, "تنظیم نشده", "تنظیم نشده", "تنظیم نشده"
            _has_banner = False
            _n_targets = 0
        _tbst = "🟢 روشن" if _tb else "🔴 خاموش"
        _preview = _tbtx if len(_tbtx) <= 80 else _tbtx[:80] + "..."
        info_text = (
            "✍️ <b>تبچی</b>\n"
            "<i>دستیار پخش خودکار پیام شما</i>\n\n"
            "<blockquote>تبچی یک متن دلخواه شما را بر اساس زمان‌بندی مشخص، به صورت خودکار در یک چت یا همه گروه‌ها ارسال می‌کند.</blockquote>\n\n"
            "📊 <b>وضعیت فعلی شما:</b>\n"
            f"├ وضعیت: {_tbst}\n"
            f"├ ⏱ بازه زمانی: <code>{_tbi}</code>\n"
            f"├ 📍 مقصد اصلی: {_tbt}\n"
            f"├ 🎯 تعداد مقصدهای کدگذاری‌شده: <b>{_n_targets}</b>\n"
            f"├ 📝 متن تنظیم‌شده: <i>{_preview}</i>\n"
            f"└ 🖼 بنر: {'ثبت شده' if _has_banner else 'تنظیم نشده'}\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🎯 <b>مراحل راه‌اندازی (به ترتیب):</b>\n"
            "1️⃣ متن پیام را با <code>.تنظیم تبچی [متن]</code> تعیین کن\n"
            "2️⃣ بازه زمانی را با <code>.تنظیم زمان تبچی 5:0</code> مشخص کن (دقیقه:ثانیه)\n"
            "3️⃣ مقصدها را اضافه کن: داخل هر گروه بزن <code>.تنظیم تبچی در این چت</code> — هر مقصد یک <b>کد</b> می‌گیرد\n"
            "🔖 برای ارسال بنر (عکس/فایل + متن)، روی آن ریپلای کن و <code>.تنظیم بنر</code> بزن.\n"
            "4️⃣ در نهایت با <code>.تبچی روشن</code> آن را فعال کن\n\n"
            "🗂 <b>مدیریت مقصدها:</b>\n"
            "<code>.لیست مقصدها</code> — نمایش همه مقصدها با کد\n"
            "<code>.حذف مقصد [کد]</code> — حذف یک مقصد (مثال: <code>.حذف مقصد AB12CD</code>)\n"
            "<code>.حذف همه مقصدها</code> — پاک کردن کامل لیست\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "⚙️ <b>همه دستورات:</b>\n\n"
            "<code>.تبچی روشن</code> — شروع ارسال خودکار\n"
            "<code>.تبچی خاموش</code> — توقف ارسال خودکار\n"
            "<code>.تنظیم تبچی [متن]</code> — تعیین متن پیام\n"
            "<code>.تنظیم بنر</code> — (ریپلای روی عکس/فایل/پیام) ثبت بنر\n"
            "<code>.حذف بنر</code> — حذف بنر ثبت‌شده\n"
            "<code>.تنظیم زمان تبچی 5:0</code> — تعیین بازه (حداقل ۲۰ ثانیه)\n"
            "<code>.تنظیم تبچی در این چت</code> — افزودن این چت به لیست مقصدها\n"
            "<code>.تنظیم مقصد تمام چت ها</code> — (حالت قدیمی) مقصد: همه گروه‌ها\n"
            "<code>.لیست مقصدها</code> — نمایش لیست با کد\n"
            "<code>.حذف مقصد [کد]</code> — حذف یک مقصد\n"
            "<code>.حذف همه مقصدها</code> — حذف کل لیست\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💡 <b>نکته:</b> هر مقصدی که با <code>.تنظیم تبچی در این چت</code> اضافه کنی، یک کد یکتا می‌گیرد که با <code>.حذف مقصد [کد]</code> قابل حذف است.\n\n"
            "👇 روی هر دستور کلیک کنید تا کپی شود:"
        )
        try:
            from aiogram.types import CopyTextButton
            _copy = lambda t: InlineKeyboardButton(text=f"📋 {t}", copy_text=CopyTextButton(text=t))
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [_copy(".تبچی روشن")],
                [_copy(".تبچی خاموش")],
                [_copy(".تنظیم تبچی [متن]")],
                [_copy(".تنظیم بنر")],
                [_copy(".حذف بنر")],
                [_copy(".تنظیم زمان تبچی 5:0")],
                [_copy(".تنظیم تبچی در این چت")],
                [_copy(".لیست مقصدها")],
                [_copy(".حذف مقصد CODE")],
                [_copy(".حذف همه مقصدها")],
                [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
            ])
        except Exception:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
            ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_security":
        info_text = (
            "🛡 <b>بخش استاک و امنیت</b>\n\n"
            "<blockquote>در این بخش می‌توانید پروفایل عمومی تلگرام یک کاربر را با استفاده از آیدی عددی یا یوزرنیم استعلام بگیرید. سلف‌بات اطلاعات را از منابع عمومی می‌خواند و نتیجه را به «پیام‌های ذخیره‌شده» شما می‌فرستد.</blockquote>\n\n"
            "<b>📖 روش استفاده:</b>\n"
            "1️⃣ در هر چتی دستور <code>.استاک</code> را بفرستید.\n"
            "2️⃣ سلف از شما آیدی عددی یا یوزرنیم هدف را می‌خواهد.\n"
            "3️⃣ نتیجه در Saved Messages شما ذخیره می‌شود.\n\n"
            "<b>⛔ لغو عملیات:</b>\n"
            "<code>.انصراف</code>\n\n"
            "<b>💡 نکته:</b>\n"
            "این قابلیت فقط اطلاعات عمومی (مثل نام نمایشی و بیو) را نشان می‌دهد و به هیچ داده خصوصی دسترسی ندارد.\n\n"
            "👇 برای کپی، روی هر دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_casino_info":
        info_text = (
            "🎰 <b>بخش تقلب کازینو</b>\n\n"
            "<blockquote>با استفاده از دستور زیر می‌توانید کازینو تلگرام را مجبور کنید تا به بیشترین امتیاز (جکپات) برسد. کافیست دستور را در هر چتی ارسال کنید.</blockquote>\n\n"
            "<b>دستورات:</b>\n"
            "<code>.کازینو</code> — اسپین معمولی تا امتیاز بالا\n"

            "👇 برای کپی، روی دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_cheat", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_bowling_info":
        info_text = (
            "🎳 <b>بخش تقلب بولینگ</b>\n\n"
            "<blockquote>با استفاده از دستور زیر می‌توانید بولینگ تلگرام را مجبور کنید تا تمام هدف‌ها (Strike) را زمین بیندازد. کافیست دستور را در هر چتی ارسال کنید.</blockquote>\n\n"
            "<b>دستور:</b>\n"
            "<code>.بولینگ</code>\n\n"
            "👇 برای کپی، روی دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_cheat", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_basketball_info":
        info_text = (
            "🏀 <b>بخش تقلب بسکتبال</b>\n\n"
            "<blockquote>با استفاده از دستور زیر می‌توانید بسکتبال تلگرام را مجبور کنید تا توپ را دقیقاً داخل سبد بیندازد. کافیست دستور را در هر چتی ارسال کنید.</blockquote>\n\n"
            "<b>دستور:</b>\n"
            "<code>.بسکتبال</code>\n\n"
            "👇 برای کپی، روی دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_cheat", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_dart_info":
        info_text = (
            "🎯 <b>بخش تقلب دارت</b>\n\n"
            "<blockquote>با استفاده از دستور زیر می‌توانید دارت تلگرام را مجبور کنید دقیقاً به وسط هدف (بولزآی) بخورد. کافیست دستور را در هر چتی ارسال کنید.</blockquote>\n\n"
            "<b>دستور:</b>\n"
            "<code>.دارت</code>\n\n"
            "👇 برای کپی، روی دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_cheat", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_dice_info":
        info_text = (
            "🎲 <b>بخش تقلب تاس</b>\n\n"
            "<blockquote>با استفاده از دستورات زیر می‌توانید تاس تلگرام را مجبور کنید روی عدد دلخواه شما بایستد. کافیست دستور را در هر چتی ارسال کنید.</blockquote>\n\n"
            "<b>دستورات:</b>\n"
            "<code>.تاس 1</code>\n"
            "<code>.تاس 2</code>\n"
            "<code>.تاس 3</code>\n"
            "<code>.تاس 4</code>\n"
            "<code>.تاس 5</code>\n"
            "<code>.تاس 6</code>\n\n"
            "👇 برای کپی، روی هر دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_cheat", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_ocean" or data_str.startswith("cat_ocean_"):
        # ── OCEAN CONTROL PANEL ──────────────────────────────────────
        from bot.database import (
            get_ocean_active, get_ocean_enabled, set_ocean_active,
            set_ocean_enabled, get_ocean_target,
        )
        try:
            from selfbot.plugins.ocean import TASKS, TASK_ORDER
        except Exception:
            TASKS, TASK_ORDER = {}, []

        # Sub-routes
        if data_str.startswith("cat_ocean_toggle:"):
            key = data_str.split(":", 1)[1]
            try:
                cur = set(await get_ocean_enabled(callback.from_user.id))
                if key in cur:
                    cur.discard(key)
                else:
                    cur.add(key)
                await set_ocean_enabled(callback.from_user.id, list(cur))
                await callback.answer("✅ تغییر کرد")
            except Exception as _e:
                logging.exception("[OCEAN] toggle failed")
                try:
                    await callback.answer(f"خطا: {str(_e)[:120]}", show_alert=True)
                except Exception:
                    pass
            data_str = "cat_ocean"
        elif data_str == "cat_ocean_master":
            try:
                cur = await get_ocean_active(callback.from_user.id)
                await set_ocean_active(callback.from_user.id, 0 if cur else 1)
                await callback.answer("🟢 روشن" if not cur else "🔴 خاموش")
            except Exception as _e:
                logging.exception("[OCEAN] master toggle failed")
                try:
                    await callback.answer(f"خطا: {str(_e)[:120]}", show_alert=True)
                except Exception:
                    pass
            data_str = "cat_ocean"
        elif data_str == "cat_ocean_all_on":
            try:
                await set_ocean_enabled(callback.from_user.id, TASK_ORDER)
                await callback.answer("✅ همهٔ تسک‌ها فعال شد")
            except Exception as _e:
                logging.exception("[OCEAN] all_on failed")
                try:
                    await callback.answer(f"خطا: {str(_e)[:120]}", show_alert=True)
                except Exception:
                    pass
            data_str = "cat_ocean"
        elif data_str == "cat_ocean_all_off":
            try:
                await set_ocean_enabled(callback.from_user.id, [])
                await callback.answer("🔴 همهٔ تسک‌ها خاموش شد")
            except Exception as _e:
                logging.exception("[OCEAN] all_off failed")
                try:
                    await callback.answer(f"خطا: {str(_e)[:120]}", show_alert=True)
                except Exception:
                    pass
            data_str = "cat_ocean"

        # ── Guide hub: list of sections ──
        if data_str == "cat_ocean_guide":
            from bot.ocean_guide import SECTIONS as _GSECS, GUIDE_INTRO as _GINTRO
            _guide_style = {
                "ocean_start": "primary", "ocean_income": "success", "ocean_bank": "success",
                "ocean_tax": "danger", "ocean_property": "primary", "ocean_city": "primary",
                "ocean_gamble": "danger", "ocean_cards": "danger", "ocean_football": "success",
                "ocean_family": "danger", "ocean_heist": "danger", "ocean_rockets": "danger",
                "ocean_military": "primary", "ocean_pets": "success",
            }
            _grows = []
            for _gkey, _glabel, _gtitle, _gbody in _GSECS:
                _grows.append([InlineKeyboardButton(
                    text=_glabel,
                    callback_data=_cb(f"cat_ocean_{_gkey}", callback.from_user.id),
                    style=_guide_style.get(_gkey, "primary"),
                )])
            _grows.append([
                InlineKeyboardButton(text="⚙️ پنل خودکار", callback_data=_cb("cat_ocean", callback.from_user.id), style="success"),
                InlineKeyboardButton(text="🔙 بازگشت به بازی‌ها", callback_data=_cb("cat_games", callback.from_user.id), style="primary"),
            ])
            try:
                await _edit_panel(callback, _GINTRO, InlineKeyboardMarkup(inline_keyboard=_grows))
                await callback.answer()
            except Exception as e:
                logging.exception("[OCEAN] guide hub failed")
                try:
                    await callback.answer(f"خطا: {str(e)[:150]}", show_alert=True)
                except Exception:
                    pass
            return

        # ── Guide section detail ──
        if data_str.startswith("cat_ocean_ocean_"):
            from bot.ocean_guide import SECTION_MAP as _GSMAP
            _sec_key = data_str[len("cat_ocean_"):]
            _entry = _GSMAP.get(_sec_key)
            if not _entry:
                await callback.answer("بخش نامعتبر", show_alert=True)
                return
            _label, _title, _body = _entry
            sec_text = f"{_title}\n\n{_body}"
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔙 بازگشت به فهرست راهنما", callback_data=_cb("cat_ocean_guide", callback.from_user.id), style="primary")],
            ])
            try:
                await _edit_panel(callback, sec_text, kb)
                await callback.answer()
            except Exception as e:
                logging.exception("[OCEAN] guide section failed")
                try:
                    await callback.answer(f"خطا: {str(e)[:150]}", show_alert=True)
                except Exception:
                    pass
            return

        # ── Main Ocean control page ──
        try:
            active = await get_ocean_active(callback.from_user.id)
        except Exception:
            logging.exception("[OCEAN] get_ocean_active failed")
            active = False
        try:
            enabled = set(await get_ocean_enabled(callback.from_user.id))
        except Exception:
            logging.exception("[OCEAN] get_ocean_enabled failed")
            enabled = set()
        try:
            target = await get_ocean_target(callback.from_user.id)
        except Exception:
            logging.exception("[OCEAN] get_ocean_target failed")
            target = None
        tgt_disp = target["chat_title"] if target and target.get("chat_title") else "⚠️ تنظیم نشده"
        _on = [n for n in TASK_ORDER if n in enabled]
        _off = [n for n in TASK_ORDER if n not in enabled]

        info = (
            "🌊 <b>پنل خودکار اوشن</b>\n"
            "<i>سلف‌بات به‌جای تو در بازی اوشن فعالیت می‌کند</i>\n\n"
            f"🔌 وضعیت کلی: <b>{'🟢 روشن' if active else '🔴 خاموش'}</b>\n"
            f"📍 چت مقصد: <b>{tgt_disp}</b>\n"
            f"✅ تسک‌های فعال ({len(_on)}): <b>{len(_on)}</b> | ❌ غیرفعال: <b>{len(_off)}</b>\n\n"
            "<b>🚀 چطور روشن کنم؟</b>\n"
            "۱) داخل گروهی که ربات اوشن توش هست، دستور <code>.تنظیم مقصد اوشن</code> را بفرست.\n"
            "۲) اینجا مقصد را ببین (اگر «تنظیم نشده» بود یعنی مرحله ۱ انجام نشده).\n"
            "۳) روی تسک‌های موردنظر بزن تا 🟢 شوند.\n"
            "۴) دکمهٔ «🟢 روشن کن» را بزن.\n"
            "برای توقف هم «🔴 خاموش کن» را بزن."
        )
        rows = []
        # Master on/off
        rows.append([InlineKeyboardButton(
            text="🔴 خاموش کردن سلف‌بات" if active else "🟢 روشن کردن سلف‌بات",
            callback_data=_cb("cat_ocean_master", callback.from_user.id),
            style="danger" if active else "success",
        )])
        # Task toggles in 2-col grid
        grid = []
        for name in TASK_ORDER:
            cfg = TASKS.get(name)
            if not cfg:
                continue
            is_on = name in enabled
            grid.append(InlineKeyboardButton(
                text=f"{'🟢' if is_on else '🔴'} {cfg['emoji']} {cfg['label']}",
                callback_data=_cb(f"cat_ocean_toggle:{name}", callback.from_user.id),
                style="success" if is_on else "danger",
            ))
        for i in range(0, len(grid), 2):
            rows.append(grid[i:i + 2])
        if not grid:
            rows.append([InlineKeyboardButton(
                text="⚠️ لیست تسک‌ها بارگذاری نشد",
                callback_data=_cb("cat_ocean", callback.from_user.id),
                style="danger",
            )])
        # Bulk actions
        rows.append([
            InlineKeyboardButton(text="✅ همهٔ تسک‌ها روشن", callback_data=_cb("cat_ocean_all_on", callback.from_user.id), style="success"),
            InlineKeyboardButton(text="❌ همهٔ تسک‌ها خاموش", callback_data=_cb("cat_ocean_all_off", callback.from_user.id), style="danger"),
        ])
        # Nav
        rows.append([
            InlineKeyboardButton(text="📖 راهنمای کامل", callback_data=_cb("cat_ocean_guide", callback.from_user.id), style="primary"),
            InlineKeyboardButton(text="🔄 بروزرسانی", callback_data=_cb("cat_ocean", callback.from_user.id), style="success"),
        ])
        rows.append([InlineKeyboardButton(text="🔙 بازگشت به بازی‌ها", callback_data=_cb("cat_games", callback.from_user.id), style="primary")])
        try:
            await _edit_panel(callback, info, InlineKeyboardMarkup(inline_keyboard=rows))
            await callback.answer()
        except Exception as e:
            logging.exception("[OCEAN] main panel failed")
            try:
                await callback.answer(f"خطا: {str(e)[:150]}", show_alert=True)
            except Exception:
                pass
        return

    cat = data_str.split("_")[1]
    if cat == "games":
        games_text = (
            "🎮 <b>بخش بازی‌ها</b>\n\n"
            "بازی مورد نظر خود را انتخاب کنید:"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🐱 میویی", callback_data=_cb("cat_meowie_info", callback.from_user.id))],
            [InlineKeyboardButton(text="🌊 اوشن", callback_data=_cb("cat_ocean", callback.from_user.id), style="primary")],
            [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id), style="primary")]
        ])
        try:
            await _edit_panel(callback, games_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return





    if data_str == "cat_meowie_info":
        meowie_text = (
            "🐱 <b>بخش میویی</b>\n\n"
            "قابلیت مورد نظر را انتخاب کنید:"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🤖 میو خودکار", callback_data=_cb("cat_meow_auto", callback.from_user.id))],
            [InlineKeyboardButton(text="🐈 نجات پیشی", callback_data=_cb("cat_save_cat", callback.from_user.id))],
            [InlineKeyboardButton(text="🎣 ماهیگیری", callback_data=_cb("cat_fishing", callback.from_user.id))],
            [InlineKeyboardButton(text="❄️ یخچال", callback_data=_cb("cat_fridge", callback.from_user.id), style="primary")],
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_games", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, meowie_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_fishing" or data_str.startswith("cat_fishmode:"):
        _answered = False
        if data_str.startswith("cat_fishmode:"):
            rarity = data_str.split(":", 1)[1]
            from bot.database import get_fish_modes as _g, set_fish_mode
            _order = ["sell", "cat", "fridge"]
            try:
                _m = await _g(callback.from_user.id)
                _c = _m.get(rarity, "sell")
                _n = _order[(_order.index(_c) + 1) % len(_order)]
                await set_fish_mode(callback.from_user.id, rarity, _n)
                _answered = True
            except Exception as exc:
                try:
                    await callback.answer(f"خطا: {exc}", show_alert=True)
                except Exception:
                    pass
                return
        from bot.database import get_meow_target_db, get_fishing_active, get_fishing_interval
        try:
            target = await get_meow_target_db(callback.from_user.id)
            is_active = await get_fishing_active(callback.from_user.id)
            interval = await get_fishing_interval(callback.from_user.id)
            
            target_text = f"📍 مقصد فعلی: <b>{target['chat_title']}</b>" if target else "⚠️ مقصدی تنظیم نشده است."
            status_text = "🟢 فعال (مشغول)" if is_active else "🔴 غیرفعال (بیکار)"
            interval_display = interval if interval else "تنظیم نشده"
        except Exception as e:
            target_text = f"⚠️ خطا: {e}"
            status_text = "نامشخص"
            interval_display = "نامشخص"
            
        from bot.database import get_fish_modes
        from bot.fish_panel import build_fishing_text, build_fishing_keyboard
        try:
            modes = await get_fish_modes(callback.from_user.id)
        except Exception:
            modes = {}
        info_text = build_fishing_text(target_text, status_text, interval_display, modes)
        kb = build_fishing_keyboard(modes, callback.from_user.id)
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer("✅ تغییر کرد" if _answered else "✅ بروزرسانی شد")
        except Exception as e:
            try:
                await callback.answer(f"خطا: {e}", show_alert=True)
            except Exception:
                pass
        return

    if data_str == "cat_save_cat":
        from selfbot.plugins.save_cat import SAVE_CAT_STATUS
        status_text = "🟢 فعال (مشغول)" if SAVE_CAT_STATUS["active"] else "🔴 غیرفعال"
        if SAVE_CAT_STATUS["scanning"]:
            status_text = "🔍 در حال جستجو..."
        announce_text = ("🟢 فعال") if SAVE_CAT_STATUS.get("announce", False) else ("🔴 غیرفعال")
            
        info_text = (
            "🐈 <b>نجات پیشی</b>\n\n"
            f"📊 <b>وضعیت:</b> {status_text}\n\n"
            f"📢 <b>اعلام نجات:</b> {announce_text}\n\n"
            "<blockquote>با فعال کردن این قابلیت، سلف‌بات به صورت خودکار روی دکمه «نجات پیشی» در پیام‌های ربات میویی کلیک می‌کند تا گربه‌ها را نجات دهد.</blockquote>\n\n"
            "<b>دستورات:</b>\n"
            "<code>.نجات پیشی روشن</code> (برای شروع)\n"
            "<code>.نجات پیشی خاموش</code> (برای توقف)\n"
            "<code>.نجات در تمامی چت ها</code> (جستجوی همه گروه‌ها)\n"
            "<code>.اعلام نجات [روشن/خاموش]</code> (اعلام در Saved Messages)\n\n"
            "👇 برای کپی، روی هر دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 بروزرسانی", callback_data=_cb("cat_save_cat", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_meowie_info", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_meow_auto":
        from bot.database import get_meow_target_db, get_meow_active, get_meow_interval
        try:
            target = await get_meow_target_db(callback.from_user.id)
            interval = await get_meow_interval(callback.from_user.id)
            is_active = await get_meow_active(callback.from_user.id) and bool(interval)
            if target:
                status_text = "🟢 فعال (مشغول)" if is_active else "🔴 غیرفعال (بیکار)"
                target_text = f"📍 مقصد فعلی: <b>{target['chat_title']}</b>\n📊 وضعیت: {status_text}"
            else:
                target_text = "⚠️ مقصدی تنظیم نشده است."
        except Exception as e:
            target_text = f"⚠️ خطا در خواندن مقصد: {e}"
        
        interval_display = interval if interval else "تنظیم نشده"
        info_text = (
            "🤖 <b>میو خودکار</b>\n\n"
            "<blockquote>با استفاده از این قابلیت، می‌توانید در گروه‌هایی که ربات میویی وجود دارد، به صورت خودکار کلمه «میو» را ارسال کنید تا امتیاز جمع کنید.</blockquote>\n\n"
            f"{target_text}\n"
            f"⏱ تایم تنظیم شده: <b>{interval_display}</b>\n\n"
            "<b>مراحل:</b>\n"
            "1️⃣ ابتدا در گروه مورد نظر دستور <code>.تنظیم میویی</code> را بزنید.\n"
            "2️⃣ تایم کول‌داون خود را تنظیم کنید: <code>.تنظیم زمان میویی [دقیقه:ثانیه]</code>\n"
            "3️⃣ سپس دستور <code>.میو روشن</code> را بزنید.\n\n"
            "<b>دستور توقف:</b>\n"
            "<code>.میو خاموش</code>\n\n"
            "👇 برای کپی، روی هر دستور کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_meowie_info", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_fridge":
        from bot.database import get_meow_target_db, get_fridge_active, get_fridge_interval
        try:
            _tgt = await get_meow_target_db(callback.from_user.id)
            _active = await get_fridge_active(callback.from_user.id)
            _interval = await get_fridge_interval(callback.from_user.id)
            _tname = _tgt['chat_title'] if _tgt else None
        except Exception:
            _tgt, _active, _interval, _tname = None, False, None, None

        target_line = f"📍 <b>مقصد:</b> <b>{_tname}</b>" if _tname else "⚠️ مقصدی تنظیم نشده است."
        status = "🟢 روشن" if _active else "🔴 خاموش"
        interval_display = _interval if _interval else "تنظیم نشده"
        info_text = (
            "❄️ <b>یخچال میویی</b>\n\n"
            f"{target_line}\n"
            f"⏱ <b>تایم تنظیم شده:</b> <code>{interval_display}</code>\n"
            f"📊 <b>وضعیت:</b> {status}\n\n"
            "<blockquote>وقتی روشن باشد، سلف‌بات در تایم تعیین‌شده به گروه مقصد می‌رود و دستور <code>یخچال میویی</code> را ارسال می‌کند. ماهی‌های خام را می‌پزد و ماهی‌های پخته‌شده را طبق تنظیمات ماهیگیری (فروش یا دادن به پیشی) مدیریت می‌کند.</blockquote>\n\n"
            "<b>دستورات:</b>\n"
            "<code>.تنظیم زمان یخچال 1:0</code> (دقیقه:ثانیه)\n"
            "<code>.یخچال روشن</code>\n"
            "<code>.یخچال خاموش</code>\n\n"
            "👇 برای کپی، روی هر دستور کلیک کنید:"
        )
        try:
            from aiogram.types import CopyTextButton
            _cp = lambda t, s="primary": InlineKeyboardButton(
                text=f"📋 {t}",
                copy_text=CopyTextButton(text=t),
                style=s,
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [_cp(".تنظیم زمان یخچال 1:0", "primary")],
                [_cp(".یخچال روشن", "success"), _cp(".یخچال خاموش", "danger")],
                [InlineKeyboardButton(text="🔄 بروزرسانی", callback_data=_cb("cat_fridge", callback.from_user.id), style="primary")],
                [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_meowie_info", callback.from_user.id), style="primary")],
            ])
        except Exception:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 بروزرسانی", callback_data=_cb("cat_fridge", callback.from_user.id))],
                [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_meowie_info", callback.from_user.id))],
            ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return
    elif cat == "tools":
        tools_text = (
            "🛠 <b>بخش ابزارها</b>\n\n"
            "ابزار مورد نظر خود را انتخاب کنید:"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🧠 هوش مصنوعی (جیزس)", callback_data=_cb("tool_ai_info", callback.from_user.id))],
            [InlineKeyboardButton(text="🧮 ماشین حساب", callback_data=_cb("tool_calc_info", callback.from_user.id)), InlineKeyboardButton(text="🌐 ترجمه", callback_data=_cb("tool_translate_info", callback.from_user.id))],
            [InlineKeyboardButton(text="🛡 نگهبان چت", callback_data=_cb("tool_guardian_info", callback.from_user.id))],
            [InlineKeyboardButton(text="☠️ دشمنان", callback_data=_cb("tool_enemies_info", callback.from_user.id))],
            [InlineKeyboardButton(text="🎧 پخش مدیا در کال", callback_data=_cb("tool_voiceplay_info", callback.from_user.id))],
            [InlineKeyboardButton(text="📡 پینگ", callback_data=_cb("tool_ping_info", callback.from_user.id), style="primary")],
            [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, tools_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "tool_ping_info":
        info_text = (
            "📡 <b>ابزار پینگ (تست سرعت سلف‌بات)</b>\n\n"
            "<blockquote>با این ابزار می‌توانید میزان تاخیر (Latency) و سرعت پاسخ‌دهی سلف‌بات خود را بسنجید. عدد کمتر به معنای سرعت بالاتر است.</blockquote>\n\n"
            "<b>💡 نحوه استفاده:</b>\n"
            "در گروه یا چت خصوصی دستور زیر را ارسال کنید:\n"
            "<code>.پینگ</code> یا <code>.ping</code>\n\n"
            "<b>📊 راهنمای وضعیت:</b>\n"
            "🟢 زیر ۱۵۰ms: عالی\n"
            "🟡 ۱۵۰ تا ۳۵۰ms: خوب\n"
            "🟠 ۳۵۰ تا ۷۰۰ms: متوسط\n"
            "🔴 بالای ۷۰۰ms: ضعیف (احتمال مشکل شبکه)"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_tools", callback.from_user.id), style="primary")]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str in ("tool_calc_info", "tog_calc"):
        from bot.database import get_feature_flags, toggle_feature
        if data_str == "tog_calc":
            await toggle_feature(callback.from_user.id, "calc_on")
        flags = await get_feature_flags(callback.from_user.id)
        on = flags.get("calc_on", True)
        st = "🟢 روشن" if on else "🔴 خاموش"
        btn = "🔴 خاموش کن" if on else "🟢 روشن کن"
        info_text = (
            "🧮 <b>ماشین حساب خودکار</b>\n\n"
            f"وضعیت شما: <b>{st}</b>\n\n"
            "<blockquote>وقتی روشن باشد، هر پیامی که شامل عملگر + - * / باشد، خودکار حل می‌شود و نتیجه به همان پیام اضافه می‌شود.</blockquote>\n\n"
            "<b>مثال‌ها:</b>\n"
            "<code>5+3</code> → 8\n"
            "<code>145+3+6+158*3</code> → 628\n"
            "<code>(7-2)/5</code> → 1\n\n"
            "👇 دکمه پایین برای روشن/خاموش کردن (فقط برای حساب شما):"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=btn, callback_data=_cb("tog_calc", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_tools", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "curse_list":
        from bot.database import get_curses
        try:
            curses = await get_curses(callback.from_user.id)
        except Exception:
            curses = []
        if curses:
            lines = ["📜 <b>لیست فحش‌های شما:</b>", ""]
            for i, c in enumerate(curses[:50], 1):
                lines.append(f"{i}. <blockquote>{c}</blockquote>")
        else:
            lines = ["📜 <b>لیست فحش‌های شما خالی است.</b>", "", "با دستور <code>.افزودن فحش [متن]</code> اضافه کنید."]
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("tool_enemies_info", callback.from_user.id))]
        ])
        info_text = "\n".join(lines)
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "tool_voiceplay_info":
        info_text = (
            "🎧 <b>پخش مدیا و موسیقی در ویس‌کال</b>\n"
            "<i>سلف‌بات شما را تبدیل به دی‌جی گروه می‌کند!</i>\n\n"
            "<blockquote>این قابلیت به شما امکان می‌دهد آهنگ‌ها و ویدیوهای تلگرام را با کیفیت بالا و بدون نویز در ویس‌چت گروه پخش کنید. سلف‌بات به نمایندگی از شما وارد کال می‌شود و پخش را مدیریت می‌کند.</blockquote>\n\n"
            "🎯 <b>شروع کار در ۳ قدم:</b>\n"
            "1️⃣ روی یک فایل صوتی یا ویدیویی که می‌خواهید پخش شود، ریپلای کنید.\n"
            "2️⃣ دستور <code>.پخش اهنگ</code> یا <code>.پخش آهنگ</code> (برای فایل صوتی) یا <code>.پخش ویدیو</code> (برای فایل تصویری) را بفرستید.\n"
            "3️⃣ پنل پلی‌لیست به‌طور خودکار ساخته می‌شود و بلافاصله پخش شروع می‌شود.\n\n"
            "🎵 <b>افزودن آهنگ‌های بیشتر:</b>\n"
            "<blockquote>برای هر آهنگ جدید، دوباره روی آن ریپلای کنید و <code>.پخش اهنگ</code> بزنید. آهنگ‌های جدید در صف پلی‌لیست قرار می‌گیرند.</blockquote>\n\n"
            "🎛 <b>کنترل کامل با دکمه‌های شیشه‌ای:</b>\n"
            "• ⏮ <b>قبلی</b> — برگشت به آهنگ قبلی\n"
            "• ⏸ <b>توقف موقت</b> — مکث در پخش\n"
            "• ▶️ <b>ادامه</b> — از سرگیری پخش\n"
            "• ⏹ <b>توقف</b> — قطع کامل و خروج از کال\n"
            "• ⏭ <b>رد کردن</b> — رفتن به آهنگ بعدی (آهنگ فعلی از صف حذف می‌شود)\n\n"
            "🎬 <b>ویژگی مخصوص ویدیو:</b>\n"
            "<blockquote>فقط برای ویدیو، دکمه‌های اضافی ظاهر می‌شوند: کیفیت (480p/720p/1080p)، پرش ۱۰ ثانیه جلو و ۱۰ ثانیه عقب. برای آهنگ‌های صوتی این دکمه‌ها لازم نیستند و نمایش داده نمی‌شوند.</blockquote>\n\n"
            "⛔ <b>توقف کلی (برای همه):</b>\n"
            "<code>.توقف پخش</code>\n\n"
            "💡 <b>نکات کلیدی:</b>\n"
            "• فقط سلف‌بات شما وارد کال می‌شود تا کیفیت پخش مختل نشود.\n"
            "• اگر گروه ویس‌چت فعال ندارد، ابتدا یکی بسازید.\n"
            "• حجم فایل تأثیری در پخش ندارد، فقط زمان دانلود طولانی‌تر می‌شود.\n\n"
            "👇 برای کپی هر دستور، روی آن کلیک کنید."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت به ابزارها", callback_data=_cb("cat_tools", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "tool_translate_info":
        st = "🟢 روشن" if TRANS_ENABLED.get("on", True) else "🔴 خاموش"
        info_text = (
            "🌐 <b>مترجم هوشمند (تشخیص زبان)</b>\n\n"
            f"وضعیت: <b>{st}</b>\n\n"
            "<blockquote>متن انگلیسی بفرست → به فارسی ترجمه می‌شود.\n"
            "متن فارسی بفرست → به انگلیسی ترجمه می‌شود.\n"
            "روی ریپلای هم کار می‌کند و پیام خودت را ویرایش می‌کند.</blockquote>\n\n"
            "<b>دستور:</b>\n"
            "<code>.ترجمه Hello World</code>\n"
            "<code>.ترجمه سلام دنیا</code>\n\n"
            "👇 دکمه پایین برای روشن/خاموش کردن:"
        )
        btn = "🔴 خاموش کن" if TRANS_ENABLED.get("on", True) else "🟢 روشن کن"
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=btn, callback_data=_cb("tog_translate", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_tools", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "tog_translate":
        TRANS_ENABLED["on"] = not TRANS_ENABLED.get("on", True)
        st = "🟢 روشن" if TRANS_ENABLED["on"] else "🔴 خاموش"
        btn = "🔴 خاموش کن" if TRANS_ENABLED["on"] else "🟢 روشن کن"
        info_text = (
            "🌐 <b>مترجم هوشمند</b>\n\n"
            f"وضعیت: <b>{st}</b>\n\n"
            "<blockquote>متن انگلیسی بفرست → فارسی.\n"
            "متن فارسی بفرست → انگلیسی.</blockquote>\n\n"
            "<b>دستور:</b>\n"
            "<code>.ترجمه Hello World</code>\n"
            "<code>.ترجمه سلام دنیا</code>\n\n"
            "👇 دکمه پایین برای روشن/خاموش کردن:"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=btn, callback_data=_cb("tog_translate", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_tools", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "tool_enemies_info" or data_str.startswith("enemy_del:"):
        from bot.database import get_enemies, remove_enemy
        _removed = False
        if data_str.startswith("enemy_del:"):
            try:
                eid = int(data_str.split(":", 1)[1])
                await remove_enemy(callback.from_user.id, eid)
                _removed = True
            except Exception as exc:
                await callback.answer(f"خطا: {exc}", show_alert=True)
                return
        try:
            enemies = await get_enemies(callback.from_user.id)
        except Exception:
            enemies = []
        lines = [
            "☠️ <b>بخش دشمنان</b>",
            "",
            "<blockquote>هر شخصی که به لیست دشمنان اضافه کنی، با دیدن هر پیام او در پیوی یا گروه، سلف یک فحش از لیست فحش‌های تو به او می‌دهد.</blockquote>",
            "",
            "<b>📖 آموزش:</b>",
            "1️⃣ روی پیام شخص ریپلای کن و بزن <code>.تنظیم دشمن</code>",
            "💡 یا بدون ریپلای: <code>.تنظیم دشمن @username</code> یا <code>.تنظیم دشمن 123456789</code>",
            "2️⃣ فحش دلخواه اضافه کن: <code>.افزودن فحش [متن]</code>",
            "3️⃣ باقی‌اش را به ما بسپارید.",
            "",
            "<b>✏️ حذف دشمن:</b> با <code>.حذف دشمن @user</code> یا ریپلای + <code>.حذف دشمن</code>",
            "<b>🧹 پاکسازی فحش‌ها:</b> <code>.پاکسازی لیست فحش</code>",
            "",
        ]
        if enemies:
            lines.append(f"<b>👥 لیست دشمنان شما ({len(enemies)}):</b>")
        else:
            lines.append("<b>👥 لیست دشمنان شما:</b> هنوز خالی است.")
        kb_rows = [[InlineKeyboardButton(text="📜 فحش‌های من", callback_data=_cb("curse_list", callback.from_user.id))]]
        for e in enemies[:30]:
            nm = e["enemy_name"] or "نامشخص"
            kb_rows.append([InlineKeyboardButton(text=f"🗑 {nm} ({e['enemy_id']})", callback_data=_cb(f"enemy_del:{e['enemy_id']}", callback.from_user.id))])
        kb_rows.append([InlineKeyboardButton(text="🔄 بروزرسانی", callback_data=_cb("tool_enemies_info", callback.from_user.id))])
        kb_rows.append([InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_tools", callback.from_user.id))])
        kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
        info_text = "\n".join(lines)
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer("✅ دشمن از لیست حذف شد" if _removed else None)
        except Exception as e:
            try:
                await callback.answer(f"خطا: {e}", show_alert=True)
            except Exception:
                pass
        return

    if data_str == "cat_manage":
        from bot.database import get_setting as _gs
        try:
            _lp = await _gs(callback.from_user.id, "lock_pv", 0)
            _so = await _gs(callback.from_user.id, "secretary_on", 0)
            _stx = await _gs(callback.from_user.id, "secretary_text") or "تنظیم نشده"
        except Exception:
            _lp, _so, _stx = 0, 0, "تنظیم نشده"
        _lp_s = "🟢 فعال" if _lp else "🔴 غیرفعال"
        _so_s = "🟢 روشن" if _so else "🔴 خاموش"
        info_text = (
            "⚙️ <b>بخش مدیریت</b>\n\n"
            f"📊 <b>وضعیت فعلی:</b>\n"
            f"┣ 🔒 قفل پیوی: {_lp_s}\n"
            f"┣ 🤖 منشی: {_so_s}\n"
            f"┗ ✉️ متن منشی: <i>{_stx}</i>\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🗑 <b>حذف پیام</b>\n"
            "<blockquote>روی پیام موردنظر ریپلای کن و <code>.حذف</code> بزن تا پیام برای هر دو طرف حذف شود.\n"
            "برای پاک‌سازی گروهی: <code>.حذف 100</code> (بین ۱ تا ۱۰۰ پیام).\n"
            "در گروه‌های تاپیک‌دار فقط همان تاپیک پاک می‌شود.</blockquote>\n\n"
            "🧹 <b>پاک‌سازی کامل تاپیک</b>\n"
            "<blockquote>داخل هر تاپیکی بنویس <code>.پاکسازی تاپیک</code> تا همه پیام‌های همان تاپیک (بدون سقف) حذف شوند. تاپیک‌های دیگر دست‌نخورده می‌مانند.</blockquote>\n\n"
            "🔇 <b>سکوت کاربر</b>\n"
            "<blockquote>روی پیام کاربر ریپلای کن و <code>.سکوت</code> بزن. از آن پس هر پیام او فوراً حذف می‌شود.\n"
            "برای آزادسازی: <code>.حذف سکوت</code></blockquote>\n\n"
            "🔒 <b>قفل پیوی</b>\n"
            "<blockquote><code>.قفل پیوی</code> — روشن/خاموش\n"
            "<code>.بازکردن قفل پیوی</code> — قطعاً غیرفعال\n"
            "وقتی فعال باشد، هر پیام ورودی در پیوی حذف می‌شود.</blockquote>\n\n"
            "🤖 <b>منشی خودکار</b>\n"
            "<blockquote>1️⃣ <code>.تنظیم متن منشی [متن]</code>\n"
            "2️⃣ <code>.منشی روشن</code> یا <code>.منشی خاموش</code>\n"
            "سلف به‌طور خودکار به پیام‌های ورودی در پیوی پاسخ می‌دهد.</blockquote>\n\n"
            "💥 <b>اسپم</b>\n"
            "<blockquote><code>.اسپم متن 50</code> — متن را ۵۰ بار (۱..۱۰۰) در همین چت می‌فرستد و در پایان اعلام می‌کند.</blockquote>\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👇 روی هر دستور کلیک کن تا کپی شود."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 بروزرسانی وضعیت", callback_data=_cb("cat_manage", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_personalize" or data_str.startswith("pers_tog:"):
        from bot.database import get_setting, toggle_setting
        if data_str.startswith("pers_tog:"):
            col = data_str.split(":", 1)[1]
            try:
                await toggle_setting(callback.from_user.id, col)
                await callback.answer("✅ تغییر کرد")
            except Exception as e:
                await callback.answer(f"خطا: {e}", show_alert=True)
        ao = await get_setting(callback.from_user.id, "always_online", 0)
        at = await get_setting(callback.from_user.id, "always_typing", 0)
        asn = await get_setting(callback.from_user.id, "auto_seen", 0)
        def _st(v):
            return "روشن ✅" if v else "خاموش ❌"
        info_text = (
            "🎨 <b>شخصی‌ساز اکانت</b>\n\n"
            f"📊 <b>وضعیت فعلی:</b>\n"
            f"├ 🟢 همیشه آنلاین: {_st(ao)}\n"
            f"├ ✍️ همیشه در حال نوشتن: {_st(at)}\n"
            f"└ 👀 خواندن خودکار: {_st(asn)}\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📖 <b>راهنمای قابلیت‌ها:</b>\n\n"
            "🟢 <b>همیشه آنلاین</b>\n"
            "<blockquote>اکانت شما ۲۴ ساعته آنلاین باقی می‌ماند.\n"
            "دستور: <code>.همیشه انلاین</code></blockquote>\n\n"
            "✍️ <b>همیشه در حال نوشتن</b>\n"
            "<blockquote>در گروه‌ها وضعیت «در حال نوشتن...» نمایش داده می‌شود.\n"
            "دستور: <code>.همیشه در حال نوشتن</code></blockquote>\n\n"
            "👀 <b>خواندن خودکار</b>\n"
            "<blockquote>تمام پیام‌های دریافتی خودکار خوانده و تیک می‌خورند.\n"
            "دستور: <code>.خواندن خودکار</code></blockquote>\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👇 برای تغییر وضعیت روی دکمه‌ها کلیک کنید:"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"🟢 همیشه آنلاین: {_st(ao)}", callback_data=_cb("pers_tog:always_online", callback.from_user.id))],
            [InlineKeyboardButton(text=f"✍️ همیشه در حال نوشتن: {_st(at)}", callback_data=_cb("pers_tog:always_typing", callback.from_user.id))],
            [InlineKeyboardButton(text=f"👀 خواندن خودکار: {_st(asn)}", callback_data=_cb("pers_tog:auto_seen", callback.from_user.id))],
            [InlineKeyboardButton(text="🔄 بروزرسانی وضعیت", callback_data=_cb("cat_personalize", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "cat_live_open":
        from bot.live_panel import start_live
        try:
            from bot.database import get_panel_chat_id
            chat_id = await get_panel_chat_id(callback.from_user.id)
            if not chat_id:
                chat_id = callback.from_user.id
            await start_live(callback.from_user.id, chat_id=chat_id)
            await callback.answer("📸 پنل زنده به پیوی شما ارسال شد.")
        except Exception as e:
            logging.exception("[LIVE] open failed")
            try:
                await callback.answer(f"خطا: {str(e)[:150]}", show_alert=True)
            except Exception:
                pass
        return

    if data_str.startswith("live_refresh:"):
        try:
            uid_str = data_str.split(":", 1)[1]
            owner_id = int(uid_str)
        except Exception:
            owner_id = None
        if owner_id and callback.from_user.id != owner_id:
            await callback.answer("🚫 این پنل مخصوص شخص دیگری است.", show_alert=True)
            return
        from bot.live_panel import refresh_once
        try:
            await refresh_once(callback.from_user.id, inline_message_id=callback.inline_message_id)
            await callback.answer("✅ بروزرسانی شد")
        except Exception as e:
            logging.exception("[LIVE] refresh failed")
            try:
                await callback.answer(f"خطا: {str(e)[:150]}", show_alert=True)
            except Exception:
                pass
        return

    if data_str.startswith("live_close:"):
        try:
            uid_str = data_str.split(":", 1)[1]
            owner_id = int(uid_str)
        except Exception:
            owner_id = None
        if owner_id and callback.from_user.id != owner_id:
            await callback.answer("🚫 این پنل مخصوص شخص دیگری است.", show_alert=True)
            return
        from bot.live_panel import stop_live
        stop_live(callback.from_user.id)
        try:
            if getattr(callback, "inline_message_id", None):
                await callback.bot.edit_message_reply_markup(
                    inline_message_id=callback.inline_message_id,
                    reply_markup=None,
                )
            elif callback.message:
                await callback.message.delete()
        except Exception as _e:
            logging.warning(f"[LIVE] close cleanup failed: {_e}")
        await callback.answer("❌ پنل زنده بسته شد")
        return

    if data_str == "feat_close":
        try:
            if getattr(callback, "inline_message_id", None):
                await callback.bot.edit_message_text(
                    inline_message_id=callback.inline_message_id,
                    text="✅ پنل بسته شد.",
                    reply_markup=None,
                )
            elif callback.message:
                await callback.message.delete()
        except Exception:
            pass
        await callback.answer()
        return

    if data_str == "feat_status":
        await callback.answer("✅ سلف‌بات آنلاین است.", show_alert=True)
        return

    if data_str == "toggle_calc" or data_str == "toggle_trans" or data_str.startswith("toggle_g"):
        from bot.database import toggle_feature
        try:
            if data_str == "toggle_calc":
                new = await toggle_feature(callback.from_user.id, "calc_on")
                msg = "✅ ماشین‌حساب روشن شد" if new else "🔴 ماشین‌حساب خاموش شد"
            elif data_str == "toggle_trans":
                new = await toggle_feature(callback.from_user.id, "trans_on")
                msg = "✅ ترجمه روشن شد" if new else "🔴 ترجمه خاموش شد"
            elif data_str == "toggle_gdel":
                new = await toggle_feature(callback.from_user.id, "g_deleted")
                msg = "✅ ذخیره پیام‌های حذف‌شده روشن شد" if new else "🔴 ذخیره پیام‌های حذف‌شده خاموش شد"
            elif data_str == "toggle_gedit":
                new = await toggle_feature(callback.from_user.id, "g_edited")
                msg = "✅ ذخیره پیام‌های ویرایش‌شده روشن شد" if new else "🔴 ذخیره پیام‌های ویرایش‌شده خاموش شد"
            elif data_str == "toggle_gttl":
                new = await toggle_feature(callback.from_user.id, "g_selfdestruct")
                msg = "✅ ذخیره مدیای نابودشونده روشن شد" if new else "🔴 ذخیره مدیای نابودشونده خاموش شد"
            else:
                msg = "✅ تغییر کرد"
            await callback.answer(msg, show_alert=True)
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "back_to_panel":
        from bot.database import get_yaqoot as _gy
        balance = await _gy(callback.from_user.id)
        text, kb = _panel_main(callback.from_user.id, balance)
        try:
            await _edit_panel(callback, text, kb, parse_mode="Markdown")
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str == "tool_ai_info":
        info_text = (
            "🧠✨ <b>هوش مصنوعی جیزس (Jesus AI)</b> ✨🧠\n\n"
            "<blockquote>یک مغز دیجیتال فوق‌سریع که فکر می‌کند، جستجو می‌کند، عکس می‌آورد و لحظه‌ای جواب می‌دهد — انگار یک نابغه ۲۴ ساعته کنارته! 🚀</blockquote>\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🎯 <b>دستور جادویی:</b>\n"
            "<code>.جیزس [هر چیزی که می‌خوای]</code>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "🌟 <b>جیزس چه کارهایی بلده؟</b>\n\n"
            "💬 <b>گپ دوستانه و خلاقانه</b>\n"
            "هر سوالی داری بپرس — از فلسفه تا شوخی!\n"
            "<code>.جیزس یه جوک بامزه بگو</code>\n"
            "<code>.جیزس یک شعر عاشقانه بنویس</code>\n\n"
            "💻 <b>برنامه‌نویس حرفه‌ای</b>\n"
            "کد بنویس، باگ پیدا کن، توضیح بده.\n"
            "<code>.جیزس یه اسکریپت پایتون برای دانلود عکس بنویس</code>\n"
            "<code>.جیزس این خطا رو حل کن: IndexError</code>\n\n"
            "💎 <b>قیمت‌های لحظه‌ای (زنده از بازار)</b>\n"
            "دلار، یورو، طلا، سکه، بیت‌کوین — مستقیم از TGJU!\n"
            "<code>.جیزس قیمت دلار به تومان</code>\n"
            "<code>.جیزس قیمت طلای ۱۸ عیار</code>\n"
            "<code>.جیزس سکه امامی چنده</code>\n\n"
            "📰 <b>خبرنگار شخصی تو</b>\n"
            "آخرین اخبار، نتایج ورزشی، اتفاقات روز.\n"
            "<code>.جیزس آخرین اخبار تکنولوژی</code>\n"
            "<code>.جیزس نتیجه بازی رئال</code>\n"
            "<code>.جیزس هوا تهران فردا چطوره</code>\n\n"
            "📝 <b>نویسنده و خلاصه‌ساز</b>\n"
            "<code>.جیزس یه کپشن برای این عکس بنویس</code>\n"
            "<code>.جیزس این متن طولانی رو خلاصه کن</code>\n\n"
            "🎓 <b>معلم خصوصی</b>\n"
            "<code>.جیزس قانون نیوتن رو ساده توضیح بده</code>\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💡 <b>نکته:</b> هرچه سؤالت واضح‌تر باشه، جواب دقیق‌تره!\n\n"
            "👇 روی هر دستور کلیک کن تا کپی شه و بفرست."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_tools", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    if data_str in ("tool_guardian_info", "tog_g_deleted", "tog_g_selfdestruct", "tog_g_edited"):
        if data_str == "tog_g_deleted":
            GUARDIAN["deleted"] = not GUARDIAN.get("deleted", True)
        elif data_str == "tog_g_selfdestruct":
            GUARDIAN["selfdestruct"] = not GUARDIAN.get("selfdestruct", True)
        elif data_str == "tog_g_edited":
            GUARDIAN["edited"] = not GUARDIAN.get("edited", True)
        def _st(v):
            return "🟢 روشن" if v else "🔴 خاموش"
        def _lbl(v):
            return "🔴 خاموش کن" if v else "🟢 روشن کن"
        d, s, e = GUARDIAN.get("deleted", True), GUARDIAN.get("selfdestruct", True), GUARDIAN.get("edited", True)
        info_text = (
            "🛡 <b>نگهبان چت (Chat Guardian)</b>\n\n"
            "<blockquote>از پیام‌هایت محافظت می‌کند: پیام‌های حذف‌شده، رسانه‌های نابودشونده و پیام‌های ویرایش‌شده را در «پیام‌های ذخیره‌شده» نگه می‌دارد.</blockquote>\n\n"
            "━━━━━━━━━━━━━━\n"
            "🗑 <b>سیو پیام حذف شده</b>\n"
            f"وضعیت: {_st(d)}\n"
            "<blockquote>اگر کسی در پیوی تو پیامی بفرستد و بعد حذفش کند، سلف آن را فوراً در Saved Messages فوروارد می‌کند.</blockquote>\n\n"
            "💥 <b>سیو مدیای نابود شونده</b>\n"
            f"وضعیت: {_st(s)}\n"
            "<blockquote>عکس/ویدیوی نابودشونده (self-destruct) که برایت می‌فرستند، بلافاصله ذخیره و به Saved Messages ارسال می‌شود.</blockquote>\n\n"
            "✏️ <b>سیو پیام ویرایش شده</b>\n"
            f"وضعیت: {_st(e)}\n"
            "<blockquote>اگر پیامی ویرایش شود، نسخه قبلی و متن جدید در Saved Messages ذخیره می‌شود.</blockquote>\n\n"
            "━━━━━━━━━━━━━━\n"
            "👇 برای روشن/خاموش کردن هر بخش روی دکمه‌اش بزن:"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"🗑 سیو پیام حذف شده — {_lbl(d)}", callback_data=_cb("tog_g_deleted", callback.from_user.id))],
            [InlineKeyboardButton(text=f"💥 سیو مدیای نابود شونده — {_lbl(s)}", callback_data=_cb("tog_g_selfdestruct", callback.from_user.id))],
            [InlineKeyboardButton(text=f"✏️ سیو پیام ویرایش شده — {_lbl(e)}", callback_data=_cb("tog_g_edited", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت", callback_data=_cb("cat_tools", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, info_text, kb)
            await callback.answer("✅ ذخیره شد" if data_str != "tool_guardian_info" else "")
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    elif cat == "fun":
        await callback.answer("👁 بخش نظارت و سرگرمی (به‌زودی)", show_alert=True)
    elif cat == "cheat":
        cheat_text = (
            "🎭 <b>بخش تقلب (بازی‌های شانسی)</b>\n\n"
            "یکی از بازی‌های زیر را انتخاب کنید. (نتیجه کاملاً تصادفی است)\n"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎲 تاس", callback_data=_cb("cat_dice_info", callback.from_user.id)), InlineKeyboardButton(text="🎯 دارت", callback_data=_cb("cat_dart_info", callback.from_user.id))],
            [InlineKeyboardButton(text="🏀 بسکتبال", callback_data=_cb("cat_basketball_info", callback.from_user.id)), InlineKeyboardButton(text="🎳 بولینگ", callback_data=_cb("cat_bowling_info", callback.from_user.id))],
            [InlineKeyboardButton(text="🎰 کازینو", callback_data=_cb("cat_casino_info", callback.from_user.id))],
            [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, cheat_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)

    elif cat == "security":
        guide_text = (
            "🛡 <b>بخش استاک و امنیت</b>\n\n"
            "<blockquote>سلف ما قابلیتی برای کاربران هموار ساخته که با استفاده از آیدی عددی و یا یوزرنیم شخص، اطلاعاتی از اکانت مورد نظر را به شما نشان دهد.</blockquote>\n\n"
            "<blockquote>جهت استفاده از این قابلیت، شما با ارسال .استاک یک پیامی در سیو مسیج خود دریافت می‌کنید که منتظر دریافت آیدی عددی و یا یوزرنیم از طرف شما است و شما با ارسال آن، اطلاعاتی را در همان سیو مسیج دریافت می‌کنید.</blockquote>\n\n"
            "👇 برای کپی کردن دستور، روی آن کلیک کنید:"
        )
        from aiogram.types import CopyTextButton
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📋 کپی دستور", copy_text=CopyTextButton(text=".استاک"))],
            [InlineKeyboardButton(text="🔙 بازگشت به پنل", callback_data=_cb("back_to_panel", callback.from_user.id))]
        ])
        try:
            await _edit_panel(callback, guide_text, kb)
            await callback.answer()
        except Exception as e:
            await callback.answer(f"خطا: {e}", show_alert=True)
        return

    # Fallback: unknown callback data → avoid "query is too old" hangs
    try:
        await callback.answer()
    except Exception:
        pass

@dp.callback_query(F.data.startswith("game_"))
async def process_dice_games(callback: CallbackQuery):
    game = callback.data.split("_")[1]
    emojis = {
        "dice": "🎲",
        "dart": "🎯",
        "basketball": "🏀",
        "bowling": "🎳",
        "casino": "🎰"
    }
    try:
        if game in emojis:
            try:
                await callback.bot.send_dice(chat_id=callback.from_user.id, emoji=emojis[game])
            except Exception:
                if callback.message:
                    await callback.message.answer_dice(emoji=emojis[game])
        await callback.answer()
    except Exception:
        try:
            await callback.answer()
        except Exception:
            pass

@dp.callback_query(F.data.startswith("copy_stalk"))
async def cb_copy_stalk(callback: CallbackQuery):
    if callback.message:
        await callback.message.reply("کد کپی شد: `.استاک`", parse_mode="Markdown")
    await callback.answer("✅ دستور کپی شد!", show_alert=True)

# back_to_panel is handled inside process_inline_panel_callback
# (removed duplicate + broken handler that caused SyntaxError)

# feat_close is handled inside process_inline_panel_callback; a second handler
# here would double-answer the same callback_query and break the close action.

@dp.message(Command("start"))
async def cmd_start(message: Message):
    if MAINTENANCE_MODE and message.from_user.id != ADMIN_ID:
        await message.answer("⚠️ **ربات موقتاً خاموش است.**\n\nلطفاً بعداً تلاش کنید.")
        return
    await add_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    
    caption = (
        f"سلام **{message.from_user.first_name}** عزیز! 👋\n\n"
        "به دنیای **𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭** خوش آمدی! 🚀\n\n"
        "✨ اینجا می‌تونی سلف‌بات اختصاصی خودت رو بسازی و از تمام امکاناتش لذت ببری.\n\n"
        "👇 از منوی زیر انتخاب کن:"
    )
    
    # به جای لینک، می‌تونی آدرس عکسی که می‌خوای رو اینجا بذاری
    photo_url = "https://uploadkon.ir/uploads/d49214_26Heavenly-Jesus-Self-Promo-Banner.png"
    
    try:
        await message.answer_photo(photo=photo_url, caption=caption, reply_markup=MAIN_KEYBOARD, parse_mode="Markdown")
    except Exception:
        await message.answer(caption, reply_markup=MAIN_KEYBOARD, parse_mode="Markdown")

@dp.message(Command("users"))
async def cmd_users(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    users = await get_all_active_users()
    if not users:
        await message.answer("هیچ کاربر فعالی یافت نشد.")
        return
    text = "👥 **کاربران لاگین شده:**\n\n"
    for u in users:
        text += f"👤 {u['first_name']} | 🆔 `{u['user_id']}`\n📱 {u['phone_number']} | 💎 {u['yaqoot_balance']}\n➖➖➖➖➖\n"
    await message.answer(text, parse_mode="Markdown")




@dp.message(Command("apology"))
async def cmd_apology(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⛔ شما دسترسی به این دستور را ندارید.")
        return
    await message.answer("⏳ در حال ارسال اطلاعیه...")
    apology = (
        "🙏 **اطلاعیهٔ رسمی Jesus Self**" + NL + NL
        + "کاربر گرامی،" + NL + NL
        + "در راستای **افزایش امنیت حساب و سلف‌بات شما**، کلید رمزنگاری سشن‌ها به‌روزرسانی شد." + NL
        + "به همین دلیل، سشن‌های ذخیره‌شدهٔ قبلی قابل بازیابی نیستند و لازم است **یک بار** دوباره وارد حساب خود شوید." + NL + NL
        + "🔒 این تغییر برای **محافظت از اطلاعات شما** انجام شده است." + NL
        + "⏱ فرایند ورود کمتر از ۱ دقیقه طول می‌کشد و بعد از آن، دیگر نیازی به ورود مجدد نیست." + NL + NL
        + "با تشکر از همراهی شما 🌹" + NL
        + "تیم Jesus Self"
    )
    users = await get_all_active_users()
    sent, failed = 0, 0
    status = await message.answer(f"📤 در حال ارسال اطلاعیه به {len(users)} کاربر...")
    for u in users:
        try:
            await bot.send_message(u['user_id'], apology, parse_mode="Markdown")
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    await status.edit_text(f"✅ ارسال شد: {sent}{NL}❌ ناموفق: {failed}")


@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⛔ شما دسترسی به این دستور را ندارید.")
        return

    # Text after /broadcast (or use replied message text/media)
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    replied = message.reply_to_message
    if not payload and replied and (replied.text or replied.caption):
        payload = (replied.text or replied.caption or "").strip()
    if not payload and not (replied and (replied.photo or replied.video or replied.document)):
        await message.answer(
            "⚠️ فرمت صحیح:\n"
            "`/broadcast [متن پیام]`\n"
            "یا روی یک پیام (متن/عکس/ویدیو/فایل) ریپلای کن و `/broadcast` بزن.",
            parse_mode="Markdown",
        )
        return

    status = await message.answer("⏳ در حال ارسال به همه کاربران...")
    users = await get_all_active_users()
    ids = {u["user_id"] for u in users}
    if ADMIN_ID:
        ids.add(ADMIN_ID)

    # Auto-detect formatting: Telegram bold (<b>/<strong>) or HTML tag => HTML mode;
    # `**bold**` => Markdown; otherwise plain text. This prevents parse errors.
    low = payload.lower()
    if any(t in low for t in ("<b>", "<i>", "<u>", "<s>", "<a ", "<code>", "<pre>", "<blockquote>")):
        parse_mode = "HTML"
    elif "**" in payload or "__" in payload or "`" in payload:
        parse_mode = "Markdown"
    else:
        parse_mode = None

    async def _send_one(uid):
        if replied and (replied.photo or replied.video or replied.document):
            await bot.copy_message(chat_id=uid, from_chat_id=replied.chat.id, message_id=replied.message_id)
            return
        try:
            await bot.send_message(uid, payload, parse_mode=parse_mode)
        except Exception:
            # Fallback to plain text if formatting is invalid
            await bot.send_message(uid, payload)

    sent = 0
    failed = 0
    for uid in ids:
        try:
            await _send_one(uid)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await status.edit_text(
        f"✅ <b>ارسال نسخهٔ جدید به پایان رسید</b>\n\n"
        f"📬 موفق: <code>{sent}</code>\n❌ ناموفق: <code>{failed}</code>\n👥 کل: <code>{len(ids)}</code>",
        parse_mode="HTML",
    )


@dp.message(Command("charge"))
async def cmd_charge(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⛔ شما دسترسی به این دستور را ندارید.")
        return
    
    args = message.text.split()
    if len(args) != 3:
        await message.answer("⚠️ فرمت صحیح:\n`/charge <user_id> <amount>`\nمثال: `/charge 123456789 50`", parse_mode="Markdown")
        return
        
    try:
        target_id = int(args[1])
        amount = int(args[2])
    except ValueError:
        await message.answer("⚠️ آیدی و مقدار باید عدد باشند.")
        return
        
    await add_yaqoot(target_id, amount)
    await message.answer(f"✅ **{amount}** یاقوت به کاربر `{target_id}` اضافه شد.", parse_mode="Markdown")
    try:
        msg = (
            "💎✨ **شارژ حساب با موفقیت انجام شد!** ✨💎\n\n"
            f"🎁 مقدار **{amount}** یاقوت به کیف پول شما واریز شد.\n\n"
            "🚀 حالا می‌توانید از تمام امکانات **𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭** لذت ببرید!\n"
            "📊 برای مشاهده موجودی و زمان باقیمانده به بخش «حساب کاربری» بروید."
        )
        await bot.send_message(target_id, msg, parse_mode="Markdown")
    except Exception:
        pass

@dp.message(F.photo, F.from_user.id == ADMIN_ID, ~F.caption.startswith("PANEL_TEMPLATE"))
async def admin_set_panel_template(message: Message):
    """Admin sends a photo (optionally with caption `circle=x,y,r`) to install the
    global panel template. No user-side setup required."""
    import io as _io, re as _r
    caption = (message.caption or "").strip()
    m = _r.search(r"circle=([\d.,]+)", caption)
    circle = m.group(1) if m else None
    try:
        file_id = message.photo[-1].file_id
        tg_file = await bot.get_file(file_id)
        bio = _io.BytesIO()
        await bot.download_file(tg_file.file_path, destination=bio)
        data = bio.getvalue()
    except Exception as e:
        await message.answer(f"❌ دانلود قالب ناموفق: {e}")
        return
    from bot.thumb import push_template, invalidate
    push_template(data, circle or "0.17,0.5,0.37")
    invalidate()
    try:
        import base64 as _b64
        from bot.database import save_panel_global_template
        await save_panel_global_template(
            _b64.b64encode(data).decode("ascii"),
            circle or "0.17,0.5,0.37",
        )
        saved_note = "در دیتابیس ذخیره شد (بعد از ری‌استارت هم می‌ماند)."
    except Exception as e:
        saved_note = f"⚠️ ذخیره در دیتابیس ناموفق: {e}"
    await message.answer(
        "✅ قالب پنل ثبت شد.\n"
        f"دایره: {circle or '0.17,0.5,0.37'}\n"
        f"{saved_note}\n\n"
        "برای تغییر جای دایره، دوباره عکس را با کپشن circle=x,y,r بفرست.",
    )


@dp.message(F.text == "⚙️ مدیریت سلف")
async def cb_manage_self(message: Message):
    user_id = message.from_user.id
    text, kb = await build_manage_text(user_id)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")

async def build_manage_text(user_id):
    user = await get_user(user_id)
    balance = await get_yaqoot(user_id)
    is_active = user['is_active'] if user else 0
    status_text = "✅ سلف شما روشن است" if is_active else "❌ سلف شما خاموش است"
    total_seconds = balance * 1800
    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    text = (
        f"⚙️ <b>مدیریت سلف</b>\n\n"
        f"📊 <b>وضعیت:</b> {status_text}\n"
        f"💎 <b>موجودی یاقوت:</b> <code>{balance}</code>\n"
        f"⏳ <b>زمان باقیمانده:</b> <code>{days}</code> روز، <code>{hours}</code> ساعت، <code>{minutes}</code> دقیقه، <code>{seconds}</code> ثانیه\n\n"
        "⚠️ <b>توجه:</b> هزینه هر بار روشن کردن سلف، <b>۱۰ یاقوت</b> است."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🟢 روشن کردن", callback_data="manage_toggle_on"), InlineKeyboardButton(text="🔴 خاموش کردن", callback_data="manage_toggle_off")],
        [InlineKeyboardButton(text="🔄 بروزرسانی", callback_data="refresh_manage"), InlineKeyboardButton(text="🔙 بازگشت", callback_data="back_to_main")]
    ])
    return text, kb

@dp.callback_query(F.data == "manage_toggle_on")
async def cb_toggle_on(callback: CallbackQuery):
    user_id = callback.from_user.id
    balance = await get_yaqoot(user_id)
    if balance < 10:
        await callback.answer("❌ موجودی یاقوت شما کمتر از ۱۰ است!", show_alert=True)
        return
    try:
        # Resolve the session FIRST — never charge the user if there is nothing to start.
        from selfbot.manager import (
            ACTIVE_CLIENTS as _AC, start_user_client as _start,
            stop_user_client as _stop, ADMIN_ID as _AID,
        )
        from bot.database import get_decrypted_session as _gds
        from selfbot.config import config as _cfg
        if user_id not in _AC:
            # Prefer the freshly-saved DB session; fall back to env SESSION_STRING
            # only for the admin when nothing was saved via the bot login flow.
            _sess = await _gds(user_id)
            if not _sess and user_id == _AID:
                _sess = _cfg.SESSION_STRING
            if not _sess:
                await callback.answer(
                    "❌ سشن شما پیدا نشد. یک‌بار دیگر «✨ ساخت سلف» را انجام دهید تا سشن بازسازی شود.",
                    show_alert=True,
                )
                return
            await set_user_active(user_id, 1)
            try:
                # User explicitly pressed Start → force-claim ownership so a ghost
                # claim from a dead replica cannot block this attempt.
                try:
                    from bot.database import claim_selfbot as _force_claim
                    from selfbot.manager import HOST_ID as _HID
                    await _force_claim(user_id, _HID, force=True)
                except Exception:
                    pass
                await _start(user_id, _sess)
            except Exception as _se:
                await set_user_active(user_id, 0)
                try:
                    await _stop(user_id)
                except Exception:
                    pass
                await callback.answer(
                    f"❌ سلف روشن نشد: {str(_se)[:160]}", show_alert=True
                )
                return
            if user_id not in _AC:
                from selfbot.manager import LAST_START_ERRORS as _ERRS
                _err = _ERRS.get(user_id) or "خطای نامشخص — لاگ‌های Render را ببینید"
                await set_user_active(user_id, 0)
                await callback.answer(
                    f"❌ سلف روشن نشد:\n{_err}",
                    show_alert=True,
                )
                return
        else:
            await set_user_active(user_id, 1)
        await deduct_yaqoot(user_id, 10)
        text, kb = await build_manage_text(user_id)
        try:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass
        await callback.answer("✅ سلف شما با موفقیت روشن شد!", show_alert=True)
    except Exception as e:
        await callback.answer(f"خطا در روشن کردن: {e}", show_alert=True)

@dp.callback_query(F.data == "manage_toggle_off")
async def cb_toggle_off(callback: CallbackQuery):
    user_id = callback.from_user.id
    try:
        await set_user_active(user_id, 0)
        # Immediately drop this user's selfbot if it is running in THIS process.
        try:
            from selfbot.manager import ACTIVE_CLIENTS as _AC, stop_user_client as _stop
            if user_id in _AC:
                await _stop(user_id)
        except Exception:
            pass
        text, kb = await build_manage_text(user_id)
        try:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass
        await callback.answer("❌ سلف شما با موفقیت خاموش شد!", show_alert=True)
    except Exception as e:
        await callback.answer(f"خطا در خاموش کردن: {e}", show_alert=True)

@dp.callback_query(F.data.startswith("refresh_manage"))
async def cb_refresh_manage(callback: CallbackQuery):
    user_id = callback.from_user.id
    text, kb = await build_manage_text(user_id)
    try:
        if callback.message:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        await callback.answer("✅ بروزرسانی شد!")
    except Exception as e:
        if "message is not modified" in str(e).lower():
            await callback.answer("اطلاعات از قبل به‌روز است.", show_alert=True)
        else:
            await callback.answer(f"خطا: {e}", show_alert=True)

@dp.message(F.text == "👤 حساب کاربری")
async def cb_account(message: Message):
    user_id = message.from_user.id
    balance = await get_yaqoot(user_id)
    
    total_seconds = balance * 1800
    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    
    text = (
        "👤 **حساب کاربری شما**\n\n"
        f"🆔 **آیدی عددی:** `{user_id}`\n"
        f"💎 **موجودی یاقوت:** `{balance}`\n\n"
        f"⏳ **زمان باقیمانده:** `{days}` روز، `{hours}` ساعت، `{minutes}` دقیقه، `{seconds}` ثانیه\n\n"
        "⚠️ **توجه:** هر ۱ ساعت، ۲ یاقوت بابت اجرای سلف‌بات مصرف می‌شود."
    )
    await message.answer(text, reply_markup=BACK_KEYBOARD, parse_mode="Markdown")

@dp.callback_query(F.data.startswith("back_to_main"))
async def cb_back_to_main_inline(callback: CallbackQuery):
    try:
        if callback.message:
            try:
                await callback.message.delete()
            except Exception:
                pass
            text = "🏠 **منوی اصلی**\n\nاز دکمه‌های زیر استفاده کنید:"
            await callback.message.answer(text, reply_markup=MAIN_KEYBOARD, parse_mode="Markdown")
        await callback.answer()
    except Exception as e:
        await callback.answer(f"خطا: {e}", show_alert=True)

@dp.message(F.text == "🔙 بازگشت به منوی اصلی")
async def cb_back_to_main_keyboard(message: Message):
    text = (
        "🏠 **منوی اصلی**\n\n"
        "از دکمه‌های زیر استفاده کنید:"
    )
    await message.answer(text, reply_markup=MAIN_KEYBOARD, parse_mode="Markdown")

@dp.message(F.text == "📚 راهنما")
async def cb_help(message: Message):
    text = (
        "📚 **راهنمای 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭 Manager**\n\n"
        "✨ **برای ساخت سلف‌بات اختصاصی خود، مراحل زیر را دنبال کنید:**\n\n"
        "1️⃣ روی دکمه **«✨ ساخت سلف»** در منوی اصلی کلیک کنید.\n"
        "2️⃣ شماره موبایل خود را به همراه کد کشور (مثال: `+989123456789`) ارسال کنید.\n"
        "3️⃣ کد تایید (OTP) که تلگرام برای شما ارسال می‌کند را وارد کنید.\n"
        "4️⃣ در صورت داشتن رمز دو مرحله‌ای (2FA)، آن را وارد کنید.\n"
        "5️⃣ با موفقیت سشن شما ساخته می‌شود و سلف‌بات شما فعال می‌گردد! 🚀"
    )
    await message.answer(text, parse_mode="Markdown")

@dp.message(F.text == "📋 منو")
async def cb_menu(message: Message):
    text = (
        "📋 **دستورات ربات:**\n\n"
        "/start - شروع مجدد ربات\n"
        "/help - راهنما\n"
    )
    await message.answer(text, reply_markup=MAIN_KEYBOARD, parse_mode="Markdown")

@dp.message(Command("help"))
async def cmd_help(message: Message):
    await cb_help(message)

@dp.message(F.text == "🎮 بازی")
async def cb_game(message: Message):
    game_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🐱 میویی", callback_data="game_mew")]
    ])
    await message.answer("🎮 **بخش بازی‌ها**\n\nیک بازی رو انتخاب کن:", reply_markup=game_keyboard, parse_mode="Markdown")

# (duplicate game_ handler removed - the one at line 1400 is the active one)

@dp.message(F.text == "🚀 قابلیت‌ها")
async def cb_features(message: Message):
    text = (
        "🚀 **قابلیت‌های 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭:**\n\n"
        "• 📸 ذخیره خودکار عکس/ویدیوی زمان‌دار\n"
        "• 🎙 تبدیل متن به ویس (TTS)\n"
        "• 🎵 جستجوی آهنگ و ارسال\n"
        "• 🗑 ضدحذف پیام (به‌زودی)\n"
        "• 🤖 منشی هوش مصنوعی (به‌زودی)\n"
        "• 📥 دانلودر (به‌زودی)\n\n"
        "برای استفاده، ابتدا باید اکانت خود را متصل کنید."
    )
    await message.answer(text, parse_mode="Markdown")

@dp.message(F.text == "✨ ساخت سلف")
async def cb_login(message: Message):
    USER_STATES[message.from_user.id] = "WAITING_PHONE"
    text = (
        "🌟 **ساخت سلف‌بات اختصاصی** 🌟\n\n"
        "📱 برای ساخت سشن، شماره تلگرام خودت رو ارسال کن.\n"
        "⚡ این شماره فقط برای یک‌بار ورود استفاده می‌شود و پس از ساخت سشن رمزنگاری می‌شود.\n\n"
        "**📋 روش‌های ارسال شماره:**\n\n"
        "1️⃣ دکمه «📱 ارسال شماره من» پایین صفحه را بزن — سریع‌ترین راه\n"
        "2️⃣ یا شماره را دستی با فرمت بین‌المللی تایپ کن: `+989123456789`\n\n"
        "**⚠️ نکات مهم:**\n"
        "• شماره باید کامل و با کد کشور باشد (`+98` برای ایران)\n"
        "• اگر شماره‌ات با `0` شروع می‌شود، بجای آن `+98` بگذار\n"
        "   مثال: `09123456789` ← `+989123456789`\n\n"
        "**🔒 حریم خصوصی:**\n"
        "• شماره شما فقط برای یک‌بار ورود استفاده می‌شود\n"
        "• پس از ساخت سشن به‌صورت رمزنگاری‌شده ذخیره می‌گردد\n\n"
        "❌ برای انصراف دکمه «❌ انصراف» را بزنید."
    )
    await message.answer(text, reply_markup=PHONE_KEYBOARD, parse_mode="Markdown")

@dp.message(Command("diag"))
async def cmd_diag(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    import os
    lines = ["🔍 <b>گزارش تشخیصی سیستم</b>\n"]
    
    # 1. API credentials
    api_id = os.getenv("API_ID", "")
    api_hash = os.getenv("API_HASH", "")
    lines.append(f"1️⃣ API_ID: {'✅ Set' if api_id else '❌ MISSING'}")
    lines.append(f"2️⃣ API_HASH: {'✅ Set' if api_hash else '❌ MISSING'}")
    lines.append(f"3️⃣ BOT_TOKEN: {'✅ Set' if os.getenv('BOT_TOKEN') else '❌ MISSING'}")
    lines.append(f"4️⃣ ADMIN_ID: `{ADMIN_ID}`")
    
    # 2. Proxy
    proxy = os.getenv("TG_PROXY", "").strip()
    lines.append(f"5️⃣ TG_PROXY: {'✅ Set' if proxy else '⚠️ Not set (may fail in Iran)'}")
    
    # 3. Database
    try:
        from bot.database import pool, get_yaqoot
        if pool is None:
            lines.append("6️⃣ Database: ❌ Pool not initialized")
        else:
            await get_yaqoot(message.from_user.id)
            lines.append("6️⃣ Database: ✅ Connected")
    except Exception as e:
        lines.append(f"6️⃣ Database: ❌ {type(e).__name__}: {str(e)[:80]}")
    
    # 4. Test Telegram connection
    lines.append("\n7️⃣ <b>تست اتصال مستقیم به تلگرام:</b>")
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from bot.login import _get_proxy
        kwargs = {"timeout": 15, "connection_retries": 1}
        px = _get_proxy()
        if px:
            kwargs["proxy"] = px
            lines.append("   🌐 با پروکسی")
        else:
            lines.append("   🌐 بدون پروکسی (مستقیم)")
        
        test_client = TelegramClient(StringSession(), int(api_id or "0"), api_hash, **kwargs)
        await asyncio.wait_for(test_client.connect(), timeout=12.0)
        me = await test_client.get_me()
        lines.append(f"   ✅ اتصال موفق! (authorized={me is not None})")
        await test_client.disconnect()
    except asyncio.TimeoutError:
        lines.append("   ❌ Timeout (تلگرام پاسخ نداد)")
    except Exception as e:
        lines.append(f"   ❌ {type(e).__name__}: {str(e)[:100]}")
    
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("testlogin"))
async def cmd_testlogin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("استفاده: `/testlogin +989123456789`", parse_mode="Markdown")
        return
    phone = _normalize_phone(parts[1])
    if not phone:
        await message.answer("❌ شماره نامعتبر")
        return
    await message.answer(f"🧪 تست ارسال کد به `{phone}`...")
    from bot.login import send_code
    client, code_hash, error = await send_code(phone)
    if client:
        try:
            await client.disconnect()
        except Exception:
            pass
    if error:
        await message.answer(f"❌ خطا:\n`{error}`", parse_mode="Markdown")
    else:
        await message.answer(f"✅ کد با موفقیت درخواست شد!\nHash: `{code_hash[:8]}...`\n\nاگر کد در تلگرام نیامد، یعنی شماره با این API_ID مجاز نیست یا تلگرام IP سرور را بلاک کرده.", parse_mode="Markdown")


@dp.message(F.text == "❌ انصراف")
async def cb_cancel(message: Message):
    uid = message.from_user.id
    USER_STATES.pop(uid, None)
    data = CLIENTS.pop(uid, None)
    TEMP_CODES.pop(uid, None)
    TEMP_CODES.pop(f"msg_{uid}", None)
    if data and data.get("client"):
        try:
            await data["client"].disconnect()
        except Exception:
            pass
    await message.answer("❌ عملیات لغو شد.", reply_markup=MAIN_KEYBOARD)




async def _do_send_code(message: Message, phone: str):
    await message.answer("⏳ در حال ارسال کد...")
    client, code_hash, error = await send_code(phone)
    if error:
        logging.error(f"[LOGIN] send_code error: {error}")
        await message.answer(f"❌ خطا در ارسال کد:\n`{error}`\n\nلطفاً مطمئن شوید شماره با فرمت صحیح وارد شده و از VPN استفاده نمی‌کنید.", reply_markup=MAIN_KEYBOARD)
        USER_STATES.pop(message.from_user.id, None)
        return
    logging.info(f"[LOGIN] Code sent to {phone}. Waiting for user input.")
    CLIENTS[message.from_user.id] = {
        "client": client,
        "phone": phone,
        "hash": code_hash,
        "sent_at": time.time(),
        "attempts": 0,
    }
    USER_STATES[message.from_user.id] = "WAITING_CODE"
    TEMP_CODES[message.from_user.id] = ""
    await show_otp_keypad(message.chat.id, message.from_user.id)
    # Switch keyboard so contact share button disappears
    try:
        await message.answer(
            "📨 کد در تلگرام شما ارسال شد. لطفاً کد ۵ رقمی را وارد کنید.",
            reply_markup=CANCEL_KEYBOARD,
        )
    except Exception:
        pass


@dp.message(F.text, _is_waiting_phone)
async def process_phone(message: Message):
    phone = _normalize_phone(message.text or "")
    if not phone:
        await message.answer(
            "❌ شماره نامعتبر است.\n\n"
            "📱 از دکمه «📱 ارسال شماره من» استفاده کن، "
            "یا با فرمت `+989123456789` بفرست.",
            reply_markup=PHONE_KEYBOARD,
            parse_mode="Markdown",
        )
        return
    await _do_send_code(message, phone)


@dp.message(F.contact, _is_waiting_phone)
async def process_contact_phone(message: Message):
    contact = message.contact
    if not contact:
        return
    if getattr(contact, "user_id", None) != message.from_user.id:
        await message.answer(
            "⚠️ لطفاً شماره خودتان را به اشتراک بگذارید.",
            reply_markup=PHONE_KEYBOARD,
        )
        return
    phone = _normalize_phone(contact.phone_number)
    if not phone:
        await message.answer(
            "❌ شماره معتبر نیست. لطفاً دوباره تلاش کنید.",
            reply_markup=PHONE_KEYBOARD,
        )
        return
    await _do_send_code(message, phone)

async def show_otp_keypad(chat_id, user_id):
    code = TEMP_CODES.get(user_id, "")
    display = code.ljust(5, "-")
    
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="1", callback_data="otp_1"), InlineKeyboardButton(text="2", callback_data="otp_2"), InlineKeyboardButton(text="3", callback_data="otp_3")],
        [InlineKeyboardButton(text="4", callback_data="otp_4"), InlineKeyboardButton(text="5", callback_data="otp_5"), InlineKeyboardButton(text="6", callback_data="otp_6")],
        [InlineKeyboardButton(text="7", callback_data="otp_7"), InlineKeyboardButton(text="8", callback_data="otp_8"), InlineKeyboardButton(text="9", callback_data="otp_9")],
        [InlineKeyboardButton(text="⌫ پاک کردن", callback_data="otp_del"), InlineKeyboardButton(text="0", callback_data="otp_0"), InlineKeyboardButton(text="✅ تایید", callback_data="otp_ok")]
    ])
    # Note: Telegram inline keyboards render LTR by default for numbers, 
    # but if the text is Persian, it might flip. The layout here ensures numbers are LTR.
    
    text = (
        "✅ کد تایید به تلگرام شما ارسال شد.\n\n"
        f"🔒 کد وارد شده: `{display}`\n\n"
        "⌨️ یا کد را با پیام معمولی بفرست (مثلاً `12345`).\n"
        "🔢 یا از دکمه‌های زیر استفاده کن:"
    )
    existing = TEMP_CODES.get(f"msg_{user_id}")
    if existing:
        try:
            await bot.edit_message_text(text=text, chat_id=chat_id, message_id=existing, reply_markup=keyboard, parse_mode="Markdown")
            return
        except Exception:
            pass
    msg = await bot.send_message(chat_id=chat_id, text=text, reply_markup=keyboard, parse_mode="Markdown")
    TEMP_CODES[f"msg_{user_id}"] = msg.message_id

@dp.callback_query(F.data.startswith("otp_"))
async def process_otp_click(callback: CallbackQuery):
    user_id = callback.from_user.id
    action = callback.data.split("_")[1]
    
    if USER_STATES.get(user_id) != "WAITING_CODE":
        await callback.answer("زمان این مرحله گذشته است. لطفاً دوباره از منوی «ساخت سلف» شروع کنید.", show_alert=True)
        return
        
    code = TEMP_CODES.get(user_id, "")
    
    if action == "del":
        code = code[:-1]
    elif action == "ok":
        if len(code) != 5:
            await callback.answer("⚠️ لطفاً کد ۵ رقمی را کامل کنید.", show_alert=True)
            return
        await callback.answer("⏳ در حال بررسی...")
        try:
            if callback.message:
                await bot.delete_message(callback.message.chat.id, callback.message.message_id)
        except Exception:
            pass
        TEMP_CODES.pop(f"msg_{user_id}", None)
        await process_code_input(callback.message, code, user_id_override=user_id)
        return
    else:
        if len(code) < 5:
            code += action
            
    TEMP_CODES[user_id] = code
    await callback.answer()
    await show_otp_keypad(callback.message.chat.id, user_id)

async def process_code_input(message: Message, code: str, user_id_override=None):
    user_id = user_id_override or (message.from_user.id if getattr(message, "from_user", None) else message.chat.id)
    data = CLIENTS.get(user_id)
    if not data:
        try:
            await message.answer("❌ خطا: سشن یافت نشد. دوباره از اول شروع کنید.", reply_markup=MAIN_KEYBOARD)
        except Exception:
            await bot.send_message(user_id, "❌ خطا: سشن یافت نشد. دوباره از اول شروع کنید.", reply_markup=MAIN_KEYBOARD)
        return

    code = _normalize_code(code)
    if len(code) != 5 or not code.isdigit():
        try:
            await message.answer("⚠️ کد باید ۵ رقم باشد. دوباره وارد کن.", reply_markup=CANCEL_KEYBOARD)
        except Exception:
            pass
        return

    sent_at = data.get("sent_at", 0)
    if sent_at and time.time() - sent_at > 300:
        err_text = "⏰ کد تایید منقضی شده است. لطفاً از «✨ ساخت سلف» دوباره شروع کن."
        try:
            await message.answer(err_text, reply_markup=MAIN_KEYBOARD)
        except Exception:
            try:
                await bot.send_message(user_id, err_text, reply_markup=MAIN_KEYBOARD)
            except Exception:
                pass
        data = CLIENTS.pop(user_id, None)
        if data and data.get("client"):
            try:
                await data["client"].disconnect()
            except Exception:
                pass
        USER_STATES.pop(user_id, None)
        TEMP_CODES.pop(user_id, None)
        TEMP_CODES.pop(f"msg_{user_id}", None)
        return

    success, error = await verify_code(data["client"], data["phone"], code, data["hash"])

    if success:
        session_string = data["client"].session.save()
        _fu = getattr(message, "from_user", None)
        _uname = getattr(_fu, "username", None) if _fu and getattr(_fu, "id", None) == user_id else None
        _fname = getattr(_fu, "first_name", None) if _fu and getattr(_fu, "id", None) == user_id else None
        if not _fname:
            try:
                _chat = await bot.get_chat(user_id)
                _uname = _uname or getattr(_chat, "username", None)
                _fname = getattr(_chat, "first_name", None) or getattr(_chat, "title", None) or "user"
            except Exception:
                _fname = "user"
        try:
            try:
                await add_user(user_id, _uname, _fname)
            except Exception as ue:
                print(f"add_user pre-save failed (non-fatal): {ue}")
            await save_session(user_id, session_string)
        except Exception as se:
            print(f"save_session failed: {se}")
        USER_STATES.pop(user_id, None)
        CLIENTS.pop(user_id, None)
        try:
            await data["client"].disconnect()
        except Exception:
            pass
        await message.answer(
            "🎉 **سلف‌بات شما با موفقیت ساخته شد!**\n\n"
            "اکنون می‌توانید از قابلیت‌های سلف استفاده کنید.",
            reply_markup=MAIN_KEYBOARD
        )
        if ADMIN_ID != 0:
            try:
                await bot.send_message(ADMIN_ID, f"🚨 **کاربر جدید لاگین کرد!**\n\n👤 نام: {_fname}\n🆔 آیدی: `{user_id}`\n📱 شماره: `{data['phone']}`")
            except Exception as e:
                print(f"Could not notify admin: {e}")
    elif error == "2FA_NEEDED":
        USER_STATES[user_id] = "WAITING_PASSWORD"
        try:
            await message.answer(
                "🔑 **رمز دو مرحله‌ای (2FA) لازم است**\n\n"
                "اکانت شما با رمز دو مرحله‌ای محافظت می‌شود.\n"
                "لطفاً **رمز (Password)** خود را همین‌جا بفرست.\n\n"
                "⚠️ این رمز فقط برای همین ورود استفاده می‌شود و ذخیره نمی‌گردد.\n"
                "برای انصراف: ❌ انصراف",
                reply_markup=CANCEL_KEYBOARD,
            )
        except Exception:
            pass
    else:
        attempts = data.get("attempts", 0) + 1
        data["attempts"] = attempts
        if attempts >= 3:
            err_text = f"❌ کد تایید ناموفق (۳ بار):\n\n{error}\n\nاز «✨ ساخت سلف» دوباره شروع کن."
            try:
                await message.answer(err_text, reply_markup=MAIN_KEYBOARD)
            except Exception:
                try:
                    await bot.send_message(user_id, err_text, reply_markup=MAIN_KEYBOARD)
                except Exception:
                    pass
            d = CLIENTS.pop(user_id, None)
            if d and d.get("client"):
                try:
                    await d["client"].disconnect()
                except Exception:
                    pass
            USER_STATES.pop(user_id, None)
            TEMP_CODES.pop(user_id, None)
            TEMP_CODES.pop(f"msg_{user_id}", None)
        else:
            err_text = f"❌ کد تایید ناموفق:\n\n{error}\n\nتلاش {attempts} از ۳. دوباره وارد کن یا کد جدید بگیر."
            retry_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 ارسال کد جدید", callback_data="resend_code")],
                [InlineKeyboardButton(text="❌ انصراف", callback_data="cancel_login")],
            ])
            try:
                await message.answer(err_text, reply_markup=retry_kb)
            except Exception:
                try:
                    await bot.send_message(user_id, err_text, reply_markup=retry_kb)
                except Exception:
                    pass
            TEMP_CODES[user_id] = ""
            try:
                chat_id = message.chat.id
            except Exception:
                chat_id = user_id
            await show_otp_keypad(chat_id, user_id)

@dp.callback_query(F.data.startswith("resend_code"))
async def resend_code_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    data = CLIENTS.get(user_id)
    if not data:
        await callback.answer("زمان این مرحله گذشته است. دوباره از منوی «ساخت سلف» شروع کنید.", show_alert=True)
        return
    try:
        sent = await data["client"].send_code_request(data["phone"])
        data["hash"] = sent.phone_code_hash
        data["attempts"] = 0
        data["sent_at"] = time.time()
        TEMP_CODES[user_id] = ""
        await callback.answer("✅ کد جدید ارسال شد.", show_alert=True)
        try:
            await show_otp_keypad(callback.message.chat.id, user_id)
        except Exception:
            pass
    except Exception as e:
        await callback.answer(f"❌ خطا در ارسال کد: {e}", show_alert=True)

@dp.callback_query(F.data.startswith("cancel_login"))
async def cancel_login_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    data = CLIENTS.pop(user_id, None)
    if data and data.get("client"):
        try:
            await data["client"].disconnect()
        except Exception:
            pass
    USER_STATES.pop(user_id, None)
    TEMP_CODES.pop(user_id, None)
    TEMP_CODES.pop(f"msg_{user_id}", None)
    await callback.answer("❌ عملیات لغو شد.")
    try:
        await callback.message.edit_text("❌ عملیات لغو شد.")
    except Exception:
        pass

@dp.message(F.text.regexp(r"^[0-9۰-۹٠-٩]{5}$"))
async def process_otp_text(message: Message):
    user_id = message.from_user.id
    if USER_STATES.get(user_id) != "WAITING_CODE":
        return
    code = _normalize_code(message.text or "")
    if len(code) != 5:
        return
    try:
        await message.delete()
    except Exception:
        pass
    await process_code_input(message, code, user_id_override=user_id)


@dp.message(F.text, _is_waiting_password)
async def process_password(message: Message):
    if USER_STATES.get(message.from_user.id) == "WAITING_PASSWORD":
        password = message.text.strip()
        data = CLIENTS.get(message.from_user.id)
        if not data:
            await message.answer("❌ خطا: سشن یافت نشد.", reply_markup=MAIN_KEYBOARD)
            return
        
        await message.answer("⏳ در حال بررسی رمز...")
        success, error = await verify_password(data["client"], password)
        if success:
            session_string = data["client"].session.save()
            try:
                # Make sure user row exists before save_session (prevents lost sessions)
                try:
                    await add_user(message.from_user.id, getattr(message.from_user, "username", None), getattr(message.from_user, "first_name", "user"))
                except Exception as ue:
                    print(f"add_user pre-save failed (non-fatal): {ue}")
                await save_session(message.from_user.id, session_string)
            except Exception as se:
                print(f"save_session failed: {se}")
            USER_STATES.pop(message.from_user.id, None)
            CLIENTS.pop(message.from_user.id, None)
            try:
                await data["client"].disconnect()
            except Exception:
                pass
            await message.answer(
                "🎉 **سلف‌بات شما با موفقیت ساخته شد!**\n\n"
                "اکنون می‌توانید از قابلیت‌های سلف استفاده کنید.",
                reply_markup=MAIN_KEYBOARD
            )
            # ارسال پیام به ادمین
            if ADMIN_ID != 0:
                try:
                    await bot.send_message(ADMIN_ID, f"🚨 **کاربر جدید لاگین کرد (2FA)!**\n\n👤 نام: {message.from_user.first_name}\n🆔 آیدی: `{message.from_user.id}`\n📱 شماره: `{data['phone']}`")
                except Exception as e:
                    print(f"Could not notify admin: {e}")
        else:
            await message.answer(f"❌ رمز اشتباه است:\n`{error}`", reply_markup=MAIN_KEYBOARD)
            USER_STATES.pop(message.from_user.id, None)
            CLIENTS.pop(message.from_user.id, None)

async def main():
    print("[OK] Jesus Self Manager is running...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped.")
