"""Panel plugin: `.پنل` opens the control panel via the management bot's inline mode.

Reverted to the stable inline path (SelfJesusBot / PANEL_BOT_USERNAME).
Premium direct-send work is parked for later; this keeps the selfbot working.
"""
import asyncio
import os
import json as _json

from telethon import events

from selfbot.config import config

_BOT_USERNAME_CACHE = {"value": None}


def _resolve_bot_username_sync() -> str:
    """Resolve the ACTUAL username of the bot whose BOT_TOKEN is configured.

    PANEL_BOT_USERNAME can drift from the real BOT_TOKEN (e.g. leftover from
    an old bot), which causes GetInlineBotResultsRequest timeouts because the
    queried username does not match the bot that is actually polling.
    """
    cached = _BOT_USERNAME_CACHE.get("value")
    if cached:
        return cached
    token = (os.getenv("BOT_TOKEN") or "").strip()
    if not token:
        return ""
    try:
        import urllib.request
        url = f"https://api.telegram.org/bot{token}/getMe"
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
        uname = ((data.get("result") or {}).get("username") or "").strip()
        if uname:
            _BOT_USERNAME_CACHE["value"] = uname
            return uname
    except Exception as exc:
        print(f"[PANEL] getMe failed: {type(exc).__name__}: {exc}")
    return ""

_BIDI_CHARS = (
    "\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
)


def _normalize(text: str) -> str:
    s = (text or "")
    for ch in _BIDI_CHARS:
        s = s.replace(ch, "")
    s = s.replace("\u200c", "")
    return s.strip()


def register(client) -> None:
    prefix = config.PREFIX or "."
    _cmds = {f"{prefix}پنل", "پنل", f"{prefix}panel", "panel"}

    async def _panel_bot_username() -> str:
        """Management bot that answers the `panel` inline query.

        Prefer the REAL username of BOT_TOKEN (via getMe) so it can never
        drift from PANEL_BOT_USERNAME. Fall back to PANEL_BOT_USERNAME.
        """
        try:
            real = await asyncio.to_thread(_resolve_bot_username_sync)
            if real:
                return real
        except Exception as exc:
            print(f"[PANEL] resolving bot username failed: {exc}")
        name = (os.getenv("PANEL_BOT_USERNAME", "SelfJesusBot") or "SelfJesusBot").strip().lstrip("@")
        return name or "SelfJesusBot"

    @client.on(events.NewMessage(outgoing=True))
    async def panel_cmd(event: events.NewMessage.Event) -> None:
        try:
            raw = (event.raw_text or "")
            if _normalize(raw) not in _cmds:
                return

            # Balance gate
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

            # Delete the .پنل command (best effort)
            async def _del():
                try:
                    await event.delete()
                except Exception:
                    pass
            delete_task = asyncio.create_task(_del())

            # Inline path: always the management bot (@SelfJesusBot).
            _bot_user = await _panel_bot_username()
            results = None
            _last_err = None
            try:
                results = await asyncio.wait_for(
                    client.inline_query(_bot_user, "panel"), timeout=20.0
                )
            except Exception as e:
                _last_err = e
            if not results:
                await delete_task
                msg = str(_last_err) if _last_err else f"{_bot_user} returned no inline results"
                hint = ""
                if "inline" in msg.lower() or "bot" in msg.lower():
                    hint = "\n\n💡 نکته: Inline Mode ربات باید در @BotFather → /setinline فعال باشد."
                hint += f"\n\n🤖 ربات: @{_bot_user}"
                try:
                    await event.edit(f"❌ خطا در باز کردن پنل: `{msg}`{hint}")
                except Exception:
                    try:
                        await client.send_message(event.chat_id, f"❌ خطا: {msg}{hint}")
                    except Exception:
                        pass
                return

            if not results:
                await delete_task
                try:
                    await event.edit("❌ پنل خالی برگشت. مطمئن شو Inline Mode ربات در @BotFather فعال است.")
                except Exception:
                    try:
                        await client.send_message(event.chat_id, "❌ پنل خالی برگشت.")
                    except Exception:
                        pass
                return

            try:
                await results[0].click(event.chat_id)
            except Exception as e:
                await delete_task
                try:
                    await event.edit(f"❌ ارسال پنل ناموفق: `{e}`")
                except Exception:
                    try:
                        await client.send_message(event.chat_id, f"❌ ارسال پنل ناموفق: {e}")
                    except Exception:
                        pass
                return
            await delete_task
        except Exception as _top_err:
            print(f"[PANEL] handler crashed: {type(_top_err).__name__}: {_top_err}")
            try:
                await client.send_message(event.chat_id, f"❌ خطای پنل: {_top_err}")
            except Exception:
                pass
