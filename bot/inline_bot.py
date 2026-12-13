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

from aiogram import Bot, Dispatcher
from aiogram.types import (
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    MessageEntity,
)

log = logging.getLogger("bot.inline_bot")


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
    if not (os.getenv("PREMIUM_BOT_TOKEN") or "").strip():
        return None
    dp2 = Dispatcher()

    @dp2.inline_query()
    async def _on_premium_inline(query: InlineQuery) -> None:
        q = (query.query or "").strip()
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
        try:
            await callback.answer()
        except Exception:
            pass

    return dp2


async def start_premium_inline_bot(delete_webhook: bool = True) -> None:
    """Start the premium-inline bot polling loop. No-op if PREMIUM_BOT_TOKEN unset."""
    token = (os.getenv("PREMIUM_BOT_TOKEN") or "").strip()
    if not token:
        return
    username = (os.getenv("PREMIUM_BOT_USERNAME") or "").strip() or "(unknown)"
    dp2 = build_premium_inline_dispatcher()
    if dp2 is None:
        return
    bot2 = Bot(token=token)
    if delete_webhook:
        try:
            await bot2.delete_webhook(drop_pending_updates=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("[premium-inline] delete_webhook failed: %s", exc)
    log.warning("[premium-inline] polling as @%s (premium bot)", username)
    try:
        await dp2.start_polling(
            bot2,
            allowed_updates=["inline_query", "callback_query"],
            handle_signals=False,
        )
    finally:
        try:
            await bot2.session.close()
        except Exception:
            pass
