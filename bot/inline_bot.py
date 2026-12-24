"""Dedicated inline-only bot for premium-emoji resends.

Why this exists
---------------
Telegram only accepts MessageEntityCustomEmoji from:
  * a Telegram Premium account, or
  * a bot whose owner has Premium (or a Fragment username).

For selfbot users whose own account is NOT Premium, the only way to
render premium emoji is to route the message through an inline bot
(via_bot). This module lets the operator run a SECOND, dedicated bot
that ONLY answers inline queries of the form `prem:<token>`, so the
friend's Premium-owned bot can serve premium emoji while the main
management bot keeps handling panels / billing / everything else.

Setup (on the friend's Premium account)
---------------------------------------
1. @BotFather -> /newbot -> pick a username
2. @BotFather -> /setinline -> enable inline mode
3. Set PREMIUM_BOT_TOKEN  = <token from BotFather>
   Set PREMIUM_BOT_USERNAME = <username without @>

The selfbot then sends `prem:<token>` to PREMIUM_BOT_USERNAME via
`client.inline_query(...)` and clicks the first result. The message is
delivered `via_bot` with real custom-emoji entities intact.

If PREMIUM_BOT_TOKEN is unset this module is a no-op — the existing
single-bot path (PANEL_BOT_USERNAME) keeps working unchanged.
"""
import hashlib
import logging
import os
try:
    import bot.ssl_ctx as _ssl_ctx  # noqa: F401 (patches ssl.create_default_context)
except Exception:
    pass

from aiogram import Bot, Dispatcher
from aiogram.types import (
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    MessageEntity,
)

log = logging.getLogger("bot.inline_bot")

# Diagnostic state for /health: whether the premium helper bot is polling.
PREMIUM_BOT_STATUS = {
    "started": False,
    "username": None,
    "error": None,
}


def _build_entities(ents_raw):
    """Build aiogram MessageEntity list from stored {"offset", "length", "document_id"} dicts.

    aiogram 3.x uses a single generic `MessageEntity` class with a
    `custom_emoji_id` field (there is no `MessageEntityCustomEmoji`
    subclass — that name is a Telethon type).
    """
    out = []
    for e in ents_raw or []:
        try:
            out.append(MessageEntity(
                type="custom_emoji",
                offset=int(e["offset"]),
                length=int(e["length"]),
                custom_emoji_id=str(e["document_id"]),
            ))
        except Exception as exc:  # noqa: BLE001
            log.warning("[premium-inline] bad entity entry %r: %s", e, exc)
    return out


async def handle_premium_inline(query: InlineQuery) -> bool:
    """Handle `prem:<token>` inline queries. Return True if consumed."""
    q = (query.query or "").strip()
    if not q.startswith("prem:"):
        return False

    token = q[len("prem:"):].strip()
    payload = None
    try:
        from bot.database import pop_premium_send
        payload = await pop_premium_send(token)
    except Exception as exc:  # noqa: BLE001
        log.warning("[premium-inline] pop_premium_send failed: %s", exc)

    if not payload:
        try:
            await query.answer([], cache_time=0, is_personal=True)
        except Exception:
            pass
        return True

    text = payload.get("t", "") or " "
    entities = _build_entities(payload.get("e", []))

    result = InlineQueryResultArticle(
        id=hashlib.md5((token + text).encode("utf-8", "ignore")).hexdigest(),
        title="✨ ارسال با ایموجی پریمیوم",
        description=text[:60],
        input_message_content=InputTextMessageContent(
            message_text=text,
            entities=entities if entities else None,
        ),
    )
    try:
        await query.answer([result], cache_time=0, is_personal=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("[premium-inline] answer failed: %s", exc)
        try:
            await query.answer([result], cache_time=0)
        except Exception as exc2:  # noqa: BLE001
            log.warning("[premium-inline] fallback answer failed: %s", exc2)
    return True


def build_premium_inline_dispatcher() -> Dispatcher | None:
    """Return a Dispatcher with the premium-inline and secure-chat handlers."""
    try:
        from bot.premium_emoji import prem_token as _pt
        _has = bool(_pt())
    except Exception:
        _has = bool((os.getenv("PREMIUM_BOT_TOKEN") or "").strip())
    if not _has:
        return None
    dp2 = Dispatcher()

    @dp2.inline_query()
    async def _on_premium_inline(query: InlineQuery) -> None:
        q = (query.query or "").strip()
        # Panel: build and answer directly here (fast, no bot.main import)
        # so Telegram never times out waiting for the inline answer.
        if q in ("panel", "پنل"):
            try:
                import hashlib as _hl
                from aiogram.types import (
                    InlineQueryResultArticle as _IQRA,
                    InputTextMessageContent as _ITMC,
                )
                from bot.panel_sender import build_landing as _bl
                _uid = int(query.from_user.id)
                # First try the full-premium variant (<tg-emoji> tags in HTML).
                # If Telegram rejects custom emoji in inline, fall back to plain.
                _text, _kb = _bl(_uid, plain=False)
                _res = _IQRA(
                    id=_hl.md5(_text.encode("utf-8", "ignore")).hexdigest(),
                    title="پنل کنترل 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭",
                    description="برای ارسال پنل کلیک کنید",
                    input_message_content=_ITMC(message_text=_text, parse_mode="HTML"),
                    reply_markup=_kb,
                )
                try:
                    await query.answer([_res], cache_time=0, is_personal=True)
                    return
                except Exception as _prem_err:
                    log.warning("[premium-panel] premium inline answer failed (%s); retrying plain", _prem_err)
                _text, _kb = _bl(_uid, plain=True)
                _res = _IQRA(
                    id=_hl.md5(_text.encode("utf-8", "ignore")).hexdigest(),
                    title="پنل کنترل 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭",
                    description="برای ارسال پنل کلیک کنید",
                    input_message_content=_ITMC(message_text=_text, parse_mode="HTML"),
                    reply_markup=_kb,
                )
                await query.answer([_res], cache_time=0, is_personal=True)
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("[premium-panel] direct inline build failed: %s", exc)
                try:
                    await query.answer([], cache_time=0, is_personal=True)
                except Exception:
                    pass
                return
        # Delegate secure-chat inline results to the management bot's
        # handler so we don't duplicate the logic here.
        if q.startswith("secure:"):
            try:
                from bot.main import _serve_secure_inline  # type: ignore
                handled = await _serve_secure_inline(query)
                if handled:
                    return
            except Exception as exc:  # noqa: BLE001
                log.warning("[secure-inline] delegation failed: %s", exc)
        consumed = await handle_premium_inline(query)
        if not consumed:
            try:
                await query.answer([], cache_time=0)
            except Exception:
                pass

    @dp2.message()
    async def _on_premium_message(message) -> None:
        """Reply to /start so the user knows the bot is ready to send the panel."""
        try:
            text = (message.text or "").strip()
            if text.startswith("/start"):
                await message.answer(
                    "✅ ربات پریمیوم فعال است.\n\n"
                    "حالا در سلف‌بات دستور `.پنل` را بفرست تا پنل با ایموجی‌های پریمیوم همین‌جا ارسال شود.",
                    parse_mode="HTML",
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("[premium-msg] reply failed: %s", exc)

    @dp2.callback_query()
    async def _on_premium_callback(callback) -> None:
        """Handle secure-chat card callbacks on the dedicated bot."""
        data = callback.data or ""
        if data.startswith("sec_view:") or data.startswith("sec_del:"):
            try:
                from bot.main import _secure_cb_impl  # type: ignore
                await _secure_cb_impl(callback)
            except Exception as exc:  # noqa: BLE001
                log.warning("[secure-inline] callback failed: %s", exc)
                try:
                    await callback.answer("خطای داخلی", show_alert=True)
                except Exception:
                    pass
            return
        # Panel buttons from the Premium-owned bot: delegate to the same
        # handler the management bot uses. callback.bot is the Premium bot,
        # so edit_message_text/inline_message_id edits the premium panel.
        _panel_prefixes = (
            "cat_", "tool_", "tog_", "pers_", "toggle_", "enemy_del:",
            "curse_", "back_to_panel", "feat_", "refresh_panel",
            "date_", "game_", "copy_stalk", "otp_", "resend_",
            "manage_", "cat_home", "refresh_manage", "back_to_main",
        )
        if data.startswith(_panel_prefixes) or data in (
            "refresh_panel", "back_to_panel", "cat_home",
        ):
            try:
                from bot.main import process_inline_panel_callback as _main_cb  # type: ignore
                await _main_cb(callback)
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("[premium-panel] callback delegation failed (%s): %s", data[:40], exc)
                try:
                    await callback.answer("خطای داخلی", show_alert=True)
                except Exception:
                    pass
                return
        try:
            await callback.answer()
        except Exception:
            pass

    return dp2


async def start_premium_inline_bot(delete_webhook: bool = True) -> None:
    """Start the premium-inline bot polling loop. No-op if PREMIUM_BOT_TOKEN unset."""
    try:
        from bot.premium_emoji import prem_token as _pt, prem_user as _pu
        token = _pt()
        username = _pu() or "(unknown)"
    except Exception:
        token = (os.getenv("PREMIUM_BOT_TOKEN") or "").strip()
        username = (os.getenv("PREMIUM_BOT_USERNAME") or "").strip() or "(unknown)"
    if not token:
        return
    PREMIUM_BOT_STATUS["username"] = username
    dp2 = build_premium_inline_dispatcher()
    if dp2 is None:
        PREMIUM_BOT_STATUS["error"] = "dispatcher unavailable"
        return
    try:
        from aiogram.client.session.aiohttp import AiohttpSession as _AS
        from bot.ssl_ctx import make_ssl_context as _msc
        _ctx = _msc()
        _kw = {"timeout": 30}
        bot2 = Bot(token=token, session=_AS(**_kw))
    except Exception:
        bot2 = Bot(token=token)
    if delete_webhook:
        try:
            await bot2.delete_webhook(drop_pending_updates=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("[premium-inline] delete_webhook failed: %s", exc)
    log.warning("[premium-inline] polling as @%s (premium bot)", username)
    PREMIUM_BOT_STATUS["started"] = True
    PREMIUM_BOT_STATUS["error"] = None
    try:
        await dp2.start_polling(
            bot2,
            allowed_updates=["message", "inline_query", "callback_query"],
            handle_signals=False,
        )
    except Exception as _poll_err:
        PREMIUM_BOT_STATUS["started"] = False
        PREMIUM_BOT_STATUS["error"] = f"{type(_poll_err).__name__}: {_poll_err}"
        log.error(
            "[premium-inline] start_polling failed: %s: %s",
            type(_poll_err).__name__, _poll_err,
        )
        raise
    finally:
        try:
            await bot2.session.close()
        except Exception:
            pass
