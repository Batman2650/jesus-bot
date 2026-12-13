"""Secure Chat plugin (`.چت مخفی` / `.چت امن`).

Why inline bot
--------------
Selfbot-generated buttons are unreliable across chats (privacy + bot API
limits on who owns callbacks). The reliable path used by real selfbots:
route the card through an inline bot. The bot serves an inline result
carrying the button card and owns its callbacks. The selfbot simply
stores {text, sender, target} in DB, queries `secure:<token>`, and
clicks the result into the current chat.

Flow
----
1. User sends in any group:
      .چت مخفی @userid <message>
   or (reply)  .چت مخفی <message>
2. Selfbot resolves the target, stores a token in DB, and asks the
   inline bot for `secure:<token>`. The first result is clicked into the
   group — a card message with two buttons appears.
3. Who sees what:
   - Target    → click «مشاهده» → bot DMs them the plaintext
   - Sender    → click «مشاهده» → alert with their own text
   - Anyone else → «این پیام برای شما نیست»
   - Sender    → click «حذف» → card deleted, token wiped

Security
--------
- The message text is NEVER in the group — only in DB (24h TTL) and
  delivered privately by the bot to the target.
- One-shot semantics: `pop_premium_send`-style delete in the view flow.
"""
import logging
import re
import secrets

from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.secure_chat")


def register(client) -> None:
    import os as _os
    p = config.PREFIX
    _ep = re.escape(p)
    me = {"id": None}

    async def _me_id():
        if me["id"] is None:
            try:
                m = await client.get_me()
                me["id"] = m.id
            except Exception:
                return None
        return me["id"]

    def _bot_username():
        # Secure chat always uses the MAIN bot (the one linked to the selfbot
        # with Inline Mode enabled). The friend's dedicated premium bot is
        # intentionally NOT used here — it's reserved for premium-emoji only.
        return (
            _os.getenv("PANEL_BOT_USERNAME")
            or "SelfJesusBot"
        ).lstrip("@")

    def _parse_target(raw: str):
        s = (raw or "").strip()
        if not s:
            return None
        s = s.lstrip("@")
        if s.lstrip("-").isdigit():
            return int(s)
        return s

    async def _resolve_target(handle):
        try:
            ent = await client.get_entity(handle)
            uid = getattr(ent, "id", None)
            name = getattr(ent, "first_name", None) or getattr(ent, "title", None) or str(handle)
            return ent, uid, name
        except Exception as e:
            log.debug(f"[secure] resolve {handle!r} failed: {e}")
            return None, None, None

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:چت مخفی|چت امن|secret chat)(?:\s+([\s\S]+))?$"))
    async def _secure_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        raw = (event.pattern_match.group(1) or "").strip()
        replied = await event.get_reply_message()
        target_uid = None
        target_name = None
        body = ""
        if replied is not None:
            try:
                rep_sender = await replied.get_sender()
            except Exception:
                rep_sender = None
            if rep_sender is None or getattr(rep_sender, "bot", False):
                await event.edit("❌ پیام ریپلای‌شده فرستندهٔ معتبری ندارد.")
                return
            target_uid = getattr(rep_sender, "id", None)
            target_name = getattr(rep_sender, "first_name", None) or "کاربر"
            if not target_uid or int(target_uid) == int(uid):
                await event.edit("❌ نمی‌توانی به خودت پیام امن بفرستی.")
                return
            body = raw
            if not body:
                await event.edit("❌ متن پیام خالی است.")
                return
        else:
            if not raw:
                await event.edit(
                    f"📖 <b>راهنمای چت امن</b>\n\n"
                    f"<b>روش ۱ (آیدی):</b>\n"
                    f"<code>{p}چت امن @user پیام محرمانه</code>\n\n"
                    f"<b>روش ۲ (ریپلای):</b>\n"
                    "روی پیام طرف ریپلای کن و بنویس:\n"
                    f"<code>{p}چت امن پیام محرمانه</code>\n\n"
                    "<blockquote>در هر دو روش، فقط فرد موردنظر با کلیک روی «مشاهده» می‌تواند متن را ببیند. "
                    "هیچ متنی داخل گروه نمی‌آید.</blockquote>",
                    parse_mode="html",
                    link_preview=False,
                )
                return
            parts = raw.split(None, 1)
            target_raw = parts[0]
            body = parts[1].strip() if len(parts) > 1 else ""
            if not body:
                await event.edit(
                    f"❌ متن پیام خالی است.\n\nمثال: <code>{p}چت امن @user سلام، این پیام محرمانه است</code>\n"
                    f"یا روی پیام طرف ریپلای کن و بنویس: <code>{p}چت امن متن پیام</code>",
                    parse_mode="html",
                )
                return
            target_handle = _parse_target(target_raw)
            if target_handle is None:
                await event.edit("❌ آیدی یا یوزرنیم مقصد را درست وارد کن.")
                return
            _peer, target_uid, target_name = await _resolve_target(target_handle)
            if target_uid is None:
                await event.edit(
                    f"❌ کاربر <code>{target_raw}</code> پیدا نشد. اول یک‌بار به او پیام بده تا شناسایی شود.",
                    parse_mode="html",
                )
                return

        token = secrets.token_urlsafe(12)
        try:
            from bot.database import store_secure_msg
            await store_secure_msg(token, uid, int(target_uid), target_name or "کاربر", body)
        except Exception as e:
            log.warning(f"[secure] store failed: {e}")
            try:
                await event.edit(f"❌ ذخیره‌سازی ناموفق: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass
            return

        # ── SECURITY: delete the command FIRST so the plaintext never sits
        # in the group longer than the network round-trip to inline bot. ──
        try:
            await event.delete()
        except Exception:
            pass

        # Route through the inline bot so buttons + callbacks are owned by the bot.
        bot_user = _bot_username()
        results = None
        try:
            results = await client.inline_query(bot_user, f"secure:{token}")
        except Exception as e:
            log.warning(f"[secure] inline_query failed: {e}")
        if not results:
            try:
                await client.send_message(
                    event.chat_id,
                    "❌ ارسال پیام امن ناموفق — Inline Mode بات در @BotFather فعال نیست.",
                )
            except Exception:
                pass
            return
        try:
            await results[0].click(event.chat_id)
        except Exception as e:
            log.warning(f"[secure] inline click failed: {e}")
            try:
                await client.send_message(
                    event.chat_id,
                    f"❌ ارسال ناموفق: <code>{e}</code>",
                    parse_mode="html",
                )
            except Exception:
                pass
            return

        # Notify the sender privately (Saved Messages) for confirmation
        try:
            await client.send_message(
                uid,
                f"🔐 <b>پیام امن ارسال شد</b>\n\n"
                f"📍 مقصد: <a href=\"tg://user?id={target_uid}\">{target_name}</a>\n"
                f"💬 پیش‌نمایش: <i>{body[:80]}</i>\n\n"
                "پس از مشاهده توسط گیرنده، در همین Saved Messages اعلان می‌گیری.",
                parse_mode="html",
                link_preview=False,
            )
        except Exception:
            pass
