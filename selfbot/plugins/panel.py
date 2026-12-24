"""Panel plugin: `.پنل` opens an inline menu of features.

Speed optimizations:
- delete the `.پنل` command in PARALLEL with the inline query (not after)
- record panel_chat_id fire-and-forget (do not block on DB)

Thumbnail: the management bot composes the avatar into the operator's template
and shows it on the landing card automatically — no user setup required.
"""
import asyncio
import os

from telethon import events

from selfbot.config import config


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    print(f"[PANEL] plugin registered — prefix={config.PREFIX!r} pattern=^\\s*{_ep}پ[\\u200c]?نل")

    # Telegram clients sometimes insert bidi marks (RLM/LRM/embedding) around
    # mixed RTL text like `.پنل` — allow them before the prefix.
    _BIDI = "\\s\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069"
    @client.on(events.NewMessage(outgoing=True))
    async def _panel_debug_watch(event: events.NewMessage.Event) -> None:
        try:
            _rt = (event.raw_text or "")
            if "پنل" in _rt or "panel" in _rt.lower():
                print(f"[PANEL-DEBUG] raw_text={_rt!r} chat={event.chat_id} out={getattr(event.message,'out',None)}")
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^[{_BIDI}]*{_ep}پ[\u200c]?نل"))
    async def panel_cmd(event: events.NewMessage.Event) -> None:
      try:
        print(f"[PANEL] command received chat={event.chat_id}")
        # Prefer the dedicated Premium-owned bot when configured so the panel
        # can carry real custom-emoji entities (sent as a DIRECT message).
        try:
            from bot.premium_emoji import prem_token as _pt, prem_user as _pu
            _prem_tok, _prem_user = _pt(), _pu()
        except Exception:
            _prem_tok = (os.getenv("PREMIUM_BOT_TOKEN") or "").strip()
            _prem_user = (os.getenv("PREMIUM_BOT_USERNAME") or "").strip().lstrip("@")
        # Inline fallback: use the Premium bot if it now has Inline Mode enabled,
        # otherwise the management bot.
        _use_prem_default = (os.getenv("PANEL_USE_PREMIUM", "1") or "1").strip().lower() in ("1", "true", "yes", "on")
        if _use_prem_default and _prem_user:
            _bot_user = _prem_user
        else:
            _bot_user = (os.getenv("PANEL_BOT_USERNAME", "SelfJesusBot") or "SelfJesusBot").lstrip("@")

        # ── Balance gate: 0 yaqoot → panel must not open at all. ──
        try:
            _me = await client.get_me()
            from bot.database import get_yaqoot as _gy
            _bal = int(await _gy(_me.id) or 0)
        except Exception:
            _bal = 1
        if _bal <= 0:
            try:
                await event.edit("💎 موجودی یاقوت شما به پایان رسیده است. لطفاً حساب خود را شارژ کنید.")
            except Exception:
                try:
                    await client.send_message(event.chat_id, "💎 موجودی یاقوت شما به پایان رسیده است. لطفاً حساب خود را شارژ کنید.")
                except Exception:
                    pass
            return

        # Fire-and-forget: record the chat id without blocking the panel
        async def _record():
            try:
                me = await client.get_me()
                from bot.database import set_panel_chat_id
                await set_panel_chat_id(me.id, event.chat_id)
            except Exception as _e:
                print(f"[PANEL] could not save panel chat id: {_e}")
        asyncio.create_task(_record())

        # Delete the `.پنل` command in parallel with the inline query
        async def _del():
            try:
                await event.delete()
            except Exception:
                pass
        delete_task = asyncio.create_task(_del())

        # Premium path is now ON by default: `.پنل` is sent directly by the
        # Premium-owned bot (custom emoji work only in direct messages).
        # Set PANEL_USE_PREMIUM=0 to go back to the old inline bot.
        _use_prem = (os.getenv("PANEL_USE_PREMIUM", "1") or "1").strip().lower() in ("1", "true", "yes", "on")
        if _use_prem:
            try:
                from bot.panel_sender import send_panel as _send_panel
                _uid = (await client.get_me()).id
                _sent = await asyncio.wait_for(
                    _send_panel(event.chat_id, _uid, landing=True), timeout=15.0
                )
                if _sent:
                    await delete_task
                    return
            except Exception as _pe:
                print(f"[PANEL] direct premium send failed: {type(_pe).__name__}: {_pe}")
            else:
                print(f"[PANEL] direct send returned {_sent!r} for chat={event.chat_id} uid={_uid}")
        # Direct-send failed (bot cannot message Saved Messages, or the user
        # hasn't /start'ed the Premium bot). Show a clear actionable message
        # instead of falling back to inline (which times out).
        await delete_task
        _pu_hint = _prem_user or "helperJesusSelfBot"
        _hint = (
            f"⚠️ ارسال پنل مستقیم ناموفق بود.\n\n"
            f"👉 یک‌بار ربات @{_pu_hint} را باز کن و دکمهٔ **Start** را بزن، "
            f"بعد دوباره `.پنل` را بفرست.\n\n"
            "(ربات‌ها نمی‌توانند به Saved Messages پیام بدهند — پنل در چت خصوصی با ربات می‌آید.)"
        )
        try:
            await client.send_message(event.chat_id, _hint)
        except Exception as _he:
            print(f"[PANEL] hint send failed: {_he}")
      except Exception as _top_err:
        import logging as _lg
        _lg.getLogger("selfbot.panel").exception("[PANEL] handler crashed: %s", _top_err)
        try:
            await client.send_message(event.chat_id, f"❌ خطای پنل: {type(_top_err).__name__}: {_top_err}")
        except Exception:
            pass
