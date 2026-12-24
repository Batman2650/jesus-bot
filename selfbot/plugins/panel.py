"""Panel plugin: `.پنل` opens the Jesus Self control panel.

Robust implementation:
- No regex pattern dependency (Telegram clients insert bidi marks around RTL
  text like `.پنل` which broke pattern matching). Instead we normalize the
  raw_text and compare.
- Uses the Premium-owned bot (`@helperJesusSelfBot`) for the panel so custom
  (premium) emojis render. Primary path: direct message from the premium bot
  to the user's private chat. Fallback: inline query on the premium bot (whose
  inline handler answers fast with a pre-built article).
- Record panel chat id fire-and-forget.
"""
import asyncio
import os

from telethon import events

from selfbot.config import config

# Characters Telegram inserts around RTL text in mixed-content messages.
_BIDI_CHARS = (
    "\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
)


def _normalize(text: str) -> str:
    """Strip bidi marks, whitespace, and ZWNJ; return a plain comparison key."""
    s = (text or "")
    for ch in _BIDI_CHARS:
        s = s.replace(ch, "")
    s = s.replace("\u200c", "")  # ZWNJ
    s = s.strip()
    return s


def register(client) -> None:
    prefix = config.PREFIX or "."
    # Valid forms of the command (after normalization): `.پنل`, `پنل`, or with
    # any custom prefix.
    _cmds = {f"{prefix}پنل", "پنل", f"{prefix}panel", "panel"}
    try:
        _conn = client.is_connected()
    except Exception:
        _conn = None
    print(f"[PANEL] register: prefix={prefix!r} cmds={_cmds!r} connected={_conn}")

    @client.on(events.NewMessage())
    async def _panel_event_probe(event: events.NewMessage.Event) -> None:
        try:
            _t = (event.raw_text or "")[:50]
            if "پنل" in _t or "panel" in _t.lower():
                print(f"[PANEL-PROBE] event text={_t!r} out={getattr(event.message,'out',None)} chat={event.chat_id} sender={event.sender_id}")
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True))
    async def panel_cmd(event: events.NewMessage.Event) -> None:
        try:
            raw = (event.raw_text or "")
            if "پنل" in raw or "panel" in raw.lower():
                print(f"[PANEL] outgoing seen raw={raw!r} norm={_normalize(raw)!r} chat={event.chat_id}")
            norm = _normalize(raw)
            if norm not in _cmds:
                return
            print(f"[PANEL] command matched chat={event.chat_id} raw={raw!r}")

            # Immediate visible feedback (edit the .پنل message) so the user
            # always sees a reaction even if later steps hang/fail.
            _status = None
            try:
                _status = await event.edit("⏳ در حال باز کردن پنل...")
                print("[PANEL] status edit ok")
            except Exception as _se:
                print(f"[PANEL] status edit failed: {type(_se).__name__}: {_se}")

            # ── Balance gate ──
            try:
                _me = await client.get_me()
                uid = int(_me.id)
                from bot.database import get_yaqoot as _gy
                _bal = int(await _gy(uid) or 0)
            except Exception:
                uid = 0
                _bal = 1
            if _bal <= 0:
                try:
                    await event.edit("💎 موجودی یاقوت شما به پایان رسیده است. لطفاً حساب خود را شارژ کنید.")
                except Exception:
                    try:
                        await client.send_message(event.chat_id, "💎 موجودی یاقوت شما به پایان رسیده است.")
                    except Exception:
                        pass
                return

            # Record chat id (fire-and-forget)
            async def _record():
                try:
                    from bot.database import set_panel_chat_id
                    await set_panel_chat_id(uid, event.chat_id)
                except Exception as _e:
                    print(f"[PANEL] could not save panel chat id: {_e}")
            asyncio.create_task(_record())

            # We'll delete the command/status message at the end.
            async def _del():
                try:
                    await event.delete()
                except Exception:
                    pass

            try:
                from bot.premium_emoji import prem_user as _pu
                _bot_user = _pu() or "helperJesusSelfBot"
            except Exception:
                _bot_user = (os.getenv("PREMIUM_BOT_USERNAME") or "helperJesusSelfBot").lstrip("@")

            # ── Primary: inline query on the Premium bot ──
            # (a bot can't DM a user who never pressed Start; inline works
            #  without Start, which is why the Premium bot exists.)
            try:
                results = await asyncio.wait_for(
                    client.inline_query(_bot_user, "panel"), timeout=20.0
                )
                if results:
                    await results[0].click(event.chat_id)
                    try:
                        await _status.delete() if _status is not None else None
                    except Exception:
                        pass
                    print("[PANEL] sent via inline")
                    return
            except Exception as _ie:
                print(f"[PANEL] inline failed: {type(_ie).__name__}: {_ie}")

            # ── Fallback: direct message (only works if user has /start'ed bot) ──
            _sent = False
            try:
                from bot.panel_sender import send_panel as _send_panel
                _sent = await asyncio.wait_for(
                    _send_panel(event.chat_id, uid, landing=True), timeout=15.0
                )
                print(f"[PANEL] direct send -> {_sent}")
            except Exception as _pe:
                print(f"[PANEL] direct send failed: {type(_pe).__name__}: {_pe}")
            if _sent:
                await _del()
                return

            # ── Both failed ──
            hint = (
                f"⚠️ ارسال پنل ناموفق بود.\n\n"
                f"لطفاً مطمئن شو Inline Mode ربات @{_bot_user} فعال است و دوباره تلاش کن."
            )
            try:
                if _status is not None:
                    await _status.edit(hint)
                else:
                    await client.send_message(event.chat_id, hint)
            except Exception as _he:
                print(f"[PANEL] hint send failed: {_he}")
                try:
                    await client.send_message(event.chat_id, hint)
                except Exception:
                    pass
        except Exception as _top_err:
            print(f"[PANEL] handler crashed: {type(_top_err).__name__}: {_top_err}")
            try:
                await client.send_message(event.chat_id, f"❌ خطای پنل: {_top_err}")
            except Exception:
                pass
