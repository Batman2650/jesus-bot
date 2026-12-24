"""Direct-send panel renderer.

Telegram does NOT allow custom/premium emojis in inline mode — only in
messages sent directly by a bot whose owner has Premium. The panel used to
be delivered via `client.inline_query(...)`, so none of the <tg-emoji>
entities ever rendered.

This module renders the panel and sends it directly with the Premium bot
(`PREMIUM_BOT_TOKEN`). It is self-contained (no bot.main import) so the
selfbot plugin can call it on a selfonly host too.
"""
import html
from typing import Optional

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from bot.premium_emoji import tg as _tg, icon as _pe_icon, upgrade_html as _upgrade_html


def _cb(data: str, uid: int) -> str:
    return f"{data}:{uid}"


def _btn(label: str, data: str, uid: int, style: str = "normal", icon: Optional[str] = None):
    styles = {
        "primary": "◤▬ {label} ▬◥",
        "accent":  "✦ ▸ {label} ◂ ✦",
        "danger":  "▬▬ ❖ {label} ❖ ▬▬",
        "tab":     "◈ {label} ◈",
        "normal":  "▸ {label} ◂",
    }
    fmt = styles.get(style, styles["normal"]).format(label=label)
    kw = {"text": fmt, "callback_data": _cb(data, uid)}
    if style in ("primary", "danger"):
        kw["style"] = style
    if icon:
        try:
            cid = _pe_icon(icon)
            if cid:
                kw["icon_custom_emoji_id"] = cid
        except Exception:
            pass
    return InlineKeyboardButton(**kw)


def _prem_user_safe() -> str:
    try:
        from bot.premium_emoji import prem_user
        return prem_user()
    except Exception:
        return "helperJesusSelfBot"


def build_landing(uid: int, plain: bool = False):
    # In inline mode Telegram rejects <tg-emoji> and icon_custom_emoji_id.
    # `plain=True` emits plain emoji text and plain buttons for inline results.
    if plain:
        _s, _st, _rk, _sp = "✨", "⭐️", "🚀", "✨"
    else:
        _s = _tg('sparkles')
        _st = _tg('star')
        _rk = _tg('rocket')
        _sp = _tg('sparkles')
    text = (
        "╭──────────────────────────────╮\n"
        f"     {_s}  <b><i>𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭</i></b>  {_s}\n"
        "╰──────────────────────────────╯\n\n"
        f"<blockquote>{_st} <b>به پنل کنترل خوش آمدی</b>\n"
        f"{_rk} روی دکمهٔ زیر بزن تا وارد شوی</blockquote>\n\n"
        f"<blockquote expandable>{_sp} <i>Jesus Self • Panel</i></blockquote>"
    )
    _icon_r = None if plain else "rocket"
    _icon_c = None if plain else "cancel"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [_btn("🚀 ورود به پنل" if plain else "ورود به پنل", "cat_home", uid, style="primary", icon=_icon_r)],
        [_btn("❌ بستن پنل" if plain else "بستن پنل", "feat_close", uid, style="danger", icon=_icon_c)],
    ])
    return text, kb


async def send_panel(chat_id: int, uid: int, landing: bool = True) -> bool:
    """Send the panel directly via the Premium bot. Returns True on success."""
    from bot.premium_emoji import prem_token as _pt
    token = _pt()
    if not token:
        print("[PANEL] PREMIUM_BOT_TOKEN not set — falling back to inline query")
        return False
    print(f"[PANEL] sending panel directly via premium bot (token ...{token[-6:]})")
    text, kb = build_landing(uid)
    try:
        text = _upgrade_html(text)
    except Exception:
        pass
    # Use TG_PROXY if set (hosts in Iran often need it to reach api.telegram.org).
    import os as _os
    _proxy = (_os.getenv("TG_PROXY", "") or "").strip() or None
    if _proxy and not any(_proxy.startswith(s) for s in ("http://", "https://", "socks5://", "socks4://")):
        _proxy = None
    try:
        from aiogram.client.session.aiohttp import AiohttpSession as _AS
        from bot.ssl_ctx import make_ssl_context as _msc
        _ctx = _msc()
        _kw = {"timeout": 20}
        if _proxy:
            _kw["proxy"] = _proxy
        if _ctx is not None:
            _kw["ssl"] = _ctx
        bot = Bot(token=token, session=_AS(**_kw))
    except Exception:
        bot = Bot(token=token)
    _last_err = None
    # Try the original chat first (works in groups / private chat with bot).
    # Then fall back to the user's private chat with the bot (requires the
    # user to have pressed /start on the premium bot once). Bots CANNOT send
    # to a user's Saved Messages — that's why .پنل in Saved Messages failed.
    import asyncio as _aio
    for _target in (chat_id, uid):
        try:
            await _aio.wait_for(
                bot.send_message(_target, text, reply_markup=kb, parse_mode="HTML"),
                timeout=10.0,
            )
            return True
        except Exception as _e:
            _last_err = _e
            print(f"[PANEL] send to {_target} failed: {type(_e).__name__}: {_e}")
    print(f"[PANEL] direct send failed (last: {_last_err}); user must /start @{_prem_user_safe()} once")
    try:
        await bot.session.close()
    except Exception:
        pass
    return False
