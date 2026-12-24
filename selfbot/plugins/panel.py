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

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پنل"))
    async def panel_cmd(event: events.NewMessage.Event) -> None:
        # Prefer the dedicated Premium-owned bot when configured so the panel
        # can carry real custom-emoji entities (sent as a DIRECT message).
        try:
            from bot.premium_emoji import prem_token as _pt, prem_user as _pu
            _prem_tok, _prem_user = _pt(), _pu()
        except Exception:
            _prem_tok = (os.getenv("PREMIUM_BOT_TOKEN") or "").strip()
            _prem_user = (os.getenv("PREMIUM_BOT_USERNAME") or "").strip().lstrip("@")
        # For the inline fallback we must use a bot with Inline Mode enabled.
        # helperJesusSelfBot has inline disabled (supports_inline_queries:false),
        # so fallback uses the management bot instead.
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

        # Premium path: send the panel DIRECTLY via the Premium-owned bot.
        # Telegram does not allow custom emojis in inline mode, so the old
        # inline_query flow could never render premium emoji.
        try:
            from bot.panel_sender import send_panel as _send_panel
            _uid = (await client.get_me()).id
            _sent = await _send_panel(event.chat_id, _uid, landing=True)
            if _sent:
                # If we were in Saved Messages, the bot had to send the panel to
                # the user's private chat with the premium bot. Tell the user
                # where to look, then delete the .پنل command.
                try:
                    if int(event.chat_id) == int(_uid):
                        _pu_hint = _prem_user or "helperJesusSelfBot"
                        await event.edit(
                            f"✅ پنل در چت خصوصی @{_pu_hint} ارسال شد. "
                            f"برو همان‌جا و روی پیام پنل کار کن."
                        )
                        await asyncio.sleep(6)
                except Exception:
                    pass
                await delete_task
                return
        except Exception as _pe:
            print(f"[PANEL] direct premium send failed: {_pe}")
        # Direct send failed → tell the user how to fix it (bot can't message
        # Saved Messages or a chat where it isn't a member).
        try:
            _pu_hint = _prem_user or "helperJesusSelfBot"
            await event.edit(
                "⚠️ ارسال پنل مستقیم ناموفق بود.\n\n"
                f"👉 یک‌بار ربات @{_pu_hint} را باز کن و دکمهٔ **Start** را بزن، "
                "سپس دوباره `.پنل` را بفرست.\n\n"
                "(ربات‌ها نمی‌توانند به Saved Messages پیام بدهند؛ باید یک‌بار /start بزنی.)"
            )
            await delete_task
            return
        except Exception:
            pass
        try:
            results = await client.inline_query(_bot_user, 'panel')
        except Exception as e:
            await delete_task
            msg = str(e)
            hint = ""
            if "inline" in msg.lower() or "bot" in msg.lower():
                hint = "\n\n💡 نکته: Inline Mode ربات باید در @BotFather → /setinline فعال باشد."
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
