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


def _tg_proxy() -> str | None:
    """Return a valid HTTP proxy URL from TG_PROXY, or None."""
    p = (os.getenv("TG_PROXY", "") or "").strip()
    if not p:
        return None
    if p.startswith(("http://", "https://")):
        return p
    return None


async def _tg_api_post(method: str, payload: dict | None = None) -> dict:
    """Call a Telegram Bot API method via aiohttp (proxy-aware: HTTP or SOCKS5)."""
    token = (os.getenv("BOT_TOKEN") or "").strip()
    if not token:
        return {}
    url = f"https://api.telegram.org/bot{token}/{method}"
    raw_proxy = (os.getenv("TG_PROXY", "") or "").strip() or None
    import aiohttp
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        if raw_proxy and raw_proxy.startswith(("socks5://", "socks4://")):
            try:
                from aiohttp_socks import ProxyConnector
                connector = ProxyConnector.from_url(raw_proxy)
                async with aiohttp.ClientSession(connector=connector, timeout=timeout) as s:
                    if payload is None:
                        async with s.get(url) as r:
                            return await r.json()
                    async with s.post(url, json=payload) as r:
                        return await r.json()
            except Exception as exc:
                print(f"[PANEL] SOCKS proxy path failed ({exc}); trying direct")
        proxy = _tg_proxy()
        async with aiohttp.ClientSession(timeout=timeout) as s:
            if payload is None:
                async with s.get(url, proxy=proxy) as r:
                    return await r.json()
            async with s.post(url, json=payload, proxy=proxy) as r:
                return await r.json()
    except Exception as exc:
        print(f"[PANEL] Bot API {method} failed: {type(exc).__name__}: {exc}")
        return {}


async def _resolve_bot_username_async() -> str:
    """Resolve the ACTUAL username of the bot whose BOT_TOKEN is configured.

    PANEL_BOT_USERNAME can drift from the real BOT_TOKEN (e.g. leftover from
    an old bot), which causes GetInlineBotResultsRequest timeouts because the
    queried username does not match the bot that is actually polling.
    """
    cached = _BOT_USERNAME_CACHE.get("value")
    if cached:
        return cached
    data = await _tg_api_post("getMe")
    uname = ((data.get("result") or {}).get("username") or "").strip()
    if uname:
        _BOT_USERNAME_CACHE["value"] = uname
    return uname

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
        """Management bot (@SelfJesusBot) that answers the `panel` inline query.

        IMPORTANT: The panel MUST always open via the main management bot
        (@SelfJesusBot, resolved from BOT_TOKEN). It must NEVER be routed to
        the premium helper bot (@helperJesusSelfBot), which exists only for
        premium-emoji inline resends.
        """
        _prem = "helperjesusSelfBot"
        try:
            from bot.premium_emoji import prem_user as _pu
            _prem = (_pu() or "").strip().lstrip("@").lower() or _prem.lower()
        except Exception:
            _prem = "helperjesusselfbot"
        try:
            real = await _resolve_bot_username_async()
            if real and real.strip().lstrip("@").lower() != _prem:
                return real
        except Exception as exc:
            print(f"[PANEL] resolving bot username failed: {exc}")
        name = (os.getenv("PANEL_BOT_USERNAME", "SelfJesusBot") or "SelfJesusBot").strip().lstrip("@")
        # Guard: never fall back to the premium helper bot.
        if not name or name.lower() == _prem:
            return "SelfJesusBot"
        return name or "SelfJesusBot"

    async def _direct_send_panel_async(chat_ids) -> bool:
        """Fallback: send the panel via Bot API sendMessage with BOT_TOKEN.

        Proxy-aware (uses TG_PROXY via aiohttp). Used when inline mode times
        out (GetInlineBotResultsRequest). Bots can only message users who
        started them / chats they are in, so we try the current chat first and
        then the user's own id.
        """
        token = (os.getenv("BOT_TOKEN") or "").strip()
        if not token:
            return False
        # Prefer the real landing message + inline keyboard from bot.panel_sender.
        text = (
            "<b>𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭</b>\n\n"
            "⭐️ به پنل کنترل خوش آمدی\n"
            "🚀 روی دکمهٔ زیر بزن تا وارد شوی"
        )
        reply_markup = None
        try:
            from bot.panel_sender import build_landing
            _t, _kb = build_landing(int(chat_ids[-1]) if chat_ids else 0, plain=True)
            text = _t
            try:
                reply_markup = _kb.model_dump(exclude_none=True)
            except Exception:
                reply_markup = None
        except Exception as _bl:
            print(f"[PANEL] landing build failed: {_bl}")
        for chat_id in chat_ids:
            if not chat_id:
                continue
            _body = {
                "chat_id": int(chat_id),
                "text": text,
                "parse_mode": "HTML",
            }
            if reply_markup:
                _body["reply_markup"] = reply_markup
            data = await _tg_api_post("sendMessage", _body)
            if data.get("ok"):
                return True
            print(f"[PANEL] direct send to {chat_id} failed: {data.get('description', 'unknown')}")
        return False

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
            import os as _os_pbg
            _bg_on = (_os_pbg.getenv("BALANCE_GATE_ENABLED", "0") or "0").strip().lower() in ("1", "true", "yes", "on")
            if _bg_on and _bal <= 0:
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

            async def _del():
                try:
                    await event.delete()
                except Exception:
                    pass

            async def _report(msg: str):
                """Always give the user visible feedback (edit if possible, else send)."""
                try:
                    await event.edit(msg)
                    return
                except Exception:
                    pass
                try:
                    await client.send_message(event.chat_id, msg)
                except Exception:
                    pass

            # Inline path: premium helper bot first, then management bot.
            _bot_user = await _panel_bot_username()
            print(f"[PANEL] inline_query -> @{_bot_user}")
            results = None
            _last_err = None
            try:
                results = await asyncio.wait_for(
                    client.inline_query(_bot_user, "panel"), timeout=20.0
                )
            except Exception as e:
                _last_err = e
                print(f"[PANEL] inline_query failed: {type(e).__name__}: {e}")

            if results:
                try:
                    await results[0].click(event.chat_id)
                    await _del()
                    return
                except Exception as e:
                    _last_err = e
                    print(f"[PANEL] inline click failed: {type(e).__name__}: {e}")

            # Inline failed / empty / click failed -> direct fallback via Bot API.
            print(f"[PANEL] inline unavailable; trying direct send (chat_id={event.chat_id}, uid={uid})")
            _sent = False
            try:
                # Only try the current chat — do NOT fall back to the bot DM
                # (uid), because users want the panel in the chat they used.
                _sent = await _direct_send_panel_async([event.chat_id])
            except Exception as _ds:
                print(f"[PANEL] direct fallback crashed: {_ds}")
            if _sent:
                await _del()
                print("[PANEL] direct send succeeded")
                return

            msg = str(_last_err) if _last_err else f"{_bot_user} returned no inline results"
            hint = ""
            if "inline" in msg.lower() or "bot" in msg.lower():
                hint = "\n\n💡 نکته: Inline Mode ربات باید در @BotFather → /setinline فعال باشد."
            hint += f"\n\n🤖 ربات: @{_bot_user}"
            await _report(f"❌ خطا در باز کردن پنل: `{msg}`{hint}")
            return
        except Exception as _top_err:
            print(f"[PANEL] handler crashed: {type(_top_err).__name__}: {_top_err}")
            try:
                await client.send_message(event.chat_id, f"❌ خطای پنل: {_top_err}")
            except Exception:
                pass
