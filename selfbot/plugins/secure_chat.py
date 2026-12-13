"""Secure Chat plugin (`.چت مخفی` / `.چت امن`).

SECURITY MODEL (read carefully)
-------------------------------
Telegram delivers a message BEFORE Telethon sees it. So if the user
writes the secret text in a group, it is ALREADY in group history by the
time we could delete it — admins can read it from Recent Actions even if
the message was deleted 0.1s later.

Conclusion: the plaintext must NEVER be typed inside a group. It must
be composed in Saved Messages (private, no admins), and only a
click-button CARD should enter the group.

Flow (two-step)
---------------
Step 1 — in any group:
    .چت امن @user          # target only, no text — safe
  The selfbot:
    • immediately deletes the command
    • stores pending state {chat_id, target_uid, target_name, sender}
    • DMs the user: «حالا در Saved Messages متن را با .چت امن <text> بفرست»

Step 2 — in Saved Messages:
    .چت امن <message text>  # body only, no target — never enters any group
  The selfbot:
    • reads pending state (the group chat_id + target)
    • stores the token in DB
    • sends the card into the pending group via inline bot
    • clears pending state

Result: no plaintext EVER enters the group. Only the card (which
contains zero message content) is posted. Admin can see the card, not
the message.

Legacy shortcut (discouraged): if the user tries `.چت امن @user <text>`
inside a group, they get a clear warning explaining why this is unsafe
and told to split into the two steps above.
"""
import logging
import re
import secrets
import time

from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.secure_chat")

# In-memory pending state, per user_id. TTL = 15 minutes.
# {uid: {"chat_id": int, "target_uid": int, "target_name": str, "ts": float}}
_PENDING: dict = {}
_PENDING_TTL = 15 * 60


def _is_saved_messages(event, uid) -> bool:
    try:
        return bool(event.is_private) and int(event.chat_id) == int(uid)
    except Exception:
        return False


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

    async def _send_card_into(chat_id, target_uid, target_name, body):
        """Store token + send card into chat_id via inline bot."""
        token = secrets.token_urlsafe(12)
        try:
            from bot.database import store_secure_msg
            await store_secure_msg(token, int(me["id"] or 0), int(target_uid), target_name or "کاربر", body)
        except Exception as e:
            log.warning(f"[secure] store failed: {e}")
            return False, str(e)
        bot_user = _bot_username()
        results = None
        try:
            results = await client.inline_query(bot_user, f"secure:{token}")
        except Exception as e:
            log.warning(f"[secure] inline_query failed: {e}")
            return False, f"inline_query: {e}"
        if not results:
            return False, "inline bot returned no results (Inline Mode disabled?)"
        try:
            await results[0].click(chat_id)
        except Exception as e:
            log.warning(f"[secure] inline click failed: {e}")
            return False, f"click: {e}"
        return True, None

    # ── Main command ──
    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:چت مخفی|چت امن|secret chat)(?:\s+([\s\S]+))?$"))
    async def _secure_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        raw = (event.pattern_match.group(1) or "").strip()
        in_saved = _is_saved_messages(event, uid)
        replied = await event.get_reply_message()

        # ─── CASE B: in Saved Messages → we are completing step 2 ───
        if in_saved:
            pending = _PENDING.get(uid)
            if pending and (time.time() - pending["ts"]) > _PENDING_TTL:
                _PENDING.pop(uid, None)
                pending = None
            if not pending:
                await event.edit(
                    "⚠️ <b>پیام امن — مرحله ۱ تکمیل نشده</b>\n\n"
                    "<blockquote>برای امنیت، ابتدا باید در <b>گروه هدف</b> این را بفرستی:\n"
                    f"<code>{p}چت امن @user</code>\n\n"
                    "(بدون متن — فقط آیدی مخاطب). بعد سلف‌بات اینجا ازت متن می‌خواد.</blockquote>",
                    parse_mode="html",
                    link_preview=False,
                )
                return
            if not raw:
                await event.edit(
                    "📝 متن پیام را همین‌جا بنویس:\n"
                    f"<code>{p}چت امن این پیام محرمانه است</code>",
                    parse_mode="html",
                )
                return
            body = raw
            ok, err = await _send_card_into(
                pending["chat_id"], pending["target_uid"],
                pending["target_name"], body,
            )
            if ok:
                _PENDING.pop(uid, None)
                await event.edit(
                    f"✅ <b>پیام امن ارسال شد</b>\n\n"
                    f"📍 مقصد: <a href=\"tg://user?id={pending['target_uid']}\">{pending['target_name']}</a>\n"
                    f"🔒 متن در گروه ذخیره نشد — فقط کارت ارسال شد.\n\n"
                    "پس از مشاهده توسط گیرنده، در همین Saved Messages اعلان می‌گیری.",
                    parse_mode="html",
                    link_preview=False,
                )
            else:
                await event.edit(
                    f"❌ ارسال ناموفق: <code>{err}</code>\n\n"
                    "<blockquote>اگر خطا مربوط به Inline Mode است، در @BotFather → /setinline بررسی کن. "
                    "اگر خطا مربوط به chat_id بود، ممکن است سلف‌بات در آن گروه هنوز شناسایی نشده باشد.</blockquote>",
                    parse_mode="html",
                )
            return

        # ─── CASE A: in a GROUP ───
        # Detect target from either explicit @user OR reply.
        target_uid = None
        target_name = None
        body = ""

        if replied is not None:
            try:
                rep_sender = await replied.get_sender()
            except Exception:
                rep_sender = None
            if rep_sender is not None and not getattr(rep_sender, "bot", False):
                target_uid = getattr(rep_sender, "id", None)
                target_name = getattr(rep_sender, "first_name", None) or "کاربر"
                body = raw  # everything the user typed after the command

        if target_uid is None and raw:
            parts = raw.split(None, 1)
            target_raw = parts[0]
            body = parts[1].strip() if len(parts) > 1 else ""
            target_handle = _parse_target(target_raw)
            if target_handle is not None:
                _peer, target_uid, target_name = await _resolve_target(target_handle)

        # Case A1: user tried to include the BODY in the group → reject.
        if target_uid is not None and body:
            # Delete the offending message FIRST (minimize exposure).
            try:
                await event.delete()
            except Exception:
                pass
            warn = (
                "⛔️ <b>پیام امن — حالت ناامن</b>\n\n"
                "<blockquote>متنی که در گروه تایپ کنی، <b>قبل از اینکه سلف‌بات ببیند</b> توسط "
                "تلگرام تحویل داده شده و در تاریخچه گروه ثبت می‌شود. حتی اگر فوراً پاک شود، "
                "ادمین‌ها در Recent Actions دیده‌اند.</blockquote>\n\n"
                "<b>✅ راه صحیح:</b>\n"
                "1️⃣ در همین گروه فقط بزن:\n"
                f"<code>{p}چت امن @user</code> (بدون متن)\n"
                "2️⃣ سپس در <b>Saved Messages</b> متن را با:\n"
                f"<code>{p}چت امن متن پیام</code>\n"
                "بفرست.\n\n"
                "<blockquote>این‌طوری متن هرگز وارد گروه نمی‌شود — فقط کارت بدون متن وارد می‌شود.</blockquote>"
            )
            try:
                # Post warning in Saved Messages so it doesn't pollute group.
                await client.send_message(uid, warn, parse_mode="html", link_preview=False)
            except Exception:
                pass
            return

        # Case A2: no body — start the pending state.
        if target_uid is None:
            # Help / status
            if raw:
                try:
                    await event.delete()
                except Exception:
                    pass
            help_text = (
                "🔐 <b>راهنمای چت امن</b>\n\n"
                f"<b>مرحله ۱ (در گروه):</b>\n<code>{p}چت امن @user</code> (یا ریپلای روی پیام طرف)\n"
                f"<b>مرحله ۲ (در Saved Messages):</b>\n<code>{p}چت امن متن محرمانه</code>\n\n"
                "<blockquote>متن هرگز وارد گروه نمی‌شود — فقط کارت ارسال می‌شود.</blockquote>"
            )
            try:
                await client.send_message(uid, help_text, parse_mode="html", link_preview=False)
            except Exception:
                pass
            return

        # Save pending state and inform the user to continue in Saved Messages.
        try:
            _PENDING[uid] = {
                "chat_id": int(event.chat_id),
                "target_uid": int(target_uid),
                "target_name": target_name or "کاربر",
                "ts": time.time(),
            }
        except Exception as e:
            log.warning(f"[secure] pending state failed: {e}")
            try:
                await event.delete()
            except Exception:
                pass
            return
        # Delete the group command NOW (only target handle, no secret text — safe)
        try:
            await event.delete()
        except Exception:
            pass
        instr = (
            "✅ <b>پیام امن — مرحله ۱ انجام شد</b>\n\n"
            f"👤 مخاطب: <a href=\"tg://user?id={target_uid}\">{target_name}</a>\n"
            f"📍 گروه هدف: ثبت شد\n\n"
            "<b>حالا در همین Saved Messages متن را بفرست:</b>\n"
            f"<code>{p}چت امن متن محرمانه‌ات</code>\n\n"
            "<blockquote>⏱ این حالت ۱۵ دقیقه فعال است. متن هرگز وارد گروه نمی‌شود.</blockquote>"
        )
        try:
            await client.send_message(uid, instr, parse_mode="html", link_preview=False)
        except Exception:
            pass
