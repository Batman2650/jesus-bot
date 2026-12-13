"""Secure Chat plugin (`.چت مخفی`).

Flow
----
1. User sends in any group:
      .چت مخفی @userid_or_username <message...>
   The selfbot IMMEDIATELY sends (via MTProto, no group history scan) a
   click-button card into the *same* group:
      🔐 پیام امن — فقط @user میتواند ببیند
   Card carries NO visible text of the message. Anyone clicking gets an
   alert/redirect depending on who they are.

2. Who sees what:
   - Target user  → click → alert + separate DM with the plaintext.
     A notice is also sent to the sender's Saved Messages: «کاربر X پیام
     شما را مشاهده کرد».
   - Sender       → click → alert showing the message (their own copy).
   - Anyone else  → alert «این پیام برای شما نیست».

3. Delete button on the card:
   - Only the SENDER can trigger it. It deletes the card message in the
     group + wipes the token from DB.

The message text NEVER appears in the group — only the button card.
Storage is one-shot, 24h TTL.
"""
import logging
import re
import secrets

from telethon import events
from telethon.tl.custom import Button

from selfbot.config import config

log = logging.getLogger("selfbot.secure_chat")


def register(client) -> None:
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

    def _parse_target(raw: str):
        """Parse '@user', '12345', or 'user_name' → (peer_input, numeric_id_or_None, display)."""
        s = (raw or "").strip()
        if not s:
            return None
        s = s.lstrip("@")
        if s.lstrip("-").isdigit():
            return int(s)
        return s

    async def _resolve_target(handle):
        """Return (peer, numeric_user_id, display_name)."""
        try:
            ent = await client.get_entity(handle)
            uid = getattr(ent, "id", None)
            name = getattr(ent, "first_name", None) or getattr(ent, "title", None) or str(handle)
            return ent, uid, name
        except Exception as e:
            log.debug(f"[secure] resolve {handle!r} failed: {e}")
            return None, None, None

    # ── Command: `.چت مخفی` / `.چت امن` ──
    # Two modes:
    #   1) Explicit target:  .چت مخفی @user <text>
    #   2) Reply mode:       (reply to target's message) .چت مخفی <text>
    # In reply mode the FIRST word is the body and the target is inferred from
    # the replied message's sender — no need to type the user id.
    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:چت مخفی|چت امن|secret chat)(?:\\s+([\\s\\S]+))?$"))
    async def _secure_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        raw = (event.pattern_match.group(1) or "").strip()
        # Detect reply mode FIRST so `.چت امن سلام` (reply) doesn't get
        # misinterpreted as target='سلام'.
        replied = await event.get_reply_message()
        target_handle = None
        target_uid = None
        target_name = None
        body = ""
        if replied is not None:
            # Reply mode — infer target from the replied message's sender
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
            body = raw  # the whole arg is the message
        else:
            # Explicit mode — first token is target, rest is body
            if not raw:
                await event.edit(
                    f"📖 <b>راهنمای چت امن</b>\\n\\n"
                    f"<b>روش ۱ (آیدی):</b>\\n"
                    f"<code>{p}چت امن @user پیام محرمانه</code>\\n\\n"
                    f"<b>روش ۲ (ریپلای):</b>\\n"
                    "روی پیام طرف ریپلای کن و بنویس:\\n"
                    f"<code>{p}چت امن پیام محرمانه</code>\\n\\n"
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
                    f"❌ متن پیام خالی است.\\n\\nمثال: <code>{p}چت امن @user سلام، این پیام محرمانه است</code>\n"
                    f"یا روی پیام طرف ریپلای کن و بنویس: <code>{p}چت امن متن پیام</code>",
                    parse_mode="html",
                )
                return
            target_handle = _parse_target(target_raw)
            if target_handle is None:
                await event.edit("❌ آیدی یا یوزرنیم مقصد را درست وارد کن.")
                return
            peer, target_uid, target_name = await _resolve_target(target_handle)
            if peer is None or target_uid is None:
                await event.edit(
                    f"❌ کاربر <code>{target_raw}</code> پیدا نشد. اول یک‌بار به او پیام بده تا شناسایی شود.",
                    parse_mode="html",
                )
                return
        # Generate token, persist
        token = secrets.token_urlsafe(12)
        try:
            from bot.database import store_secure_msg
            await store_secure_msg(token, uid, int(target_uid), body)
        except Exception as e:
            log.warning(f"[secure] store failed: {e}")
            await event.edit(f"❌ ذخیره‌سازی ناموفق: <code>{e}</code>", parse_mode="html")
            return
        # Build the card (non-text) with an inline keyboard the selfbot handles
        try:
            kb = [
                [Button.inline("👁 مشاهده پیام", data=f"secure:view:{token}"),
                 Button.inline("🗑 حذف پیام", data=f"secure:del:{token}")],
            ]
            await client.send_message(
                event.chat_id,
                f"🔐 <b>پیام امن</b>\nفقط <a href=\"tg://user?id={target_uid}\">این کاربر</a> می‌تواند محتوا را ببیند.",
                parse_mode="html",
                buttons=kb,
            )
        except Exception as e:
            log.warning(f"[secure] send failed: {e}")
            try:
                await event.edit(f"❌ ارسال ناموفق: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass
            return
        # Delete the original command so it isn't in group
        try:
            await event.delete()
        except Exception:
            pass
        # Notify sender in their Saved Messages
        try:
            await client.send_message(
                uid,
                f"🔐 <b>پیام امن ارسال شد</b>\n\n"
                f"📍 مقصد: <a href=\"tg://user?id={target_uid}\">{target_name}</a>\n"
                f"💬 پیش‌نمایش: <i>{body[:80]}</i>\n\n"
                "در Saved Messages شما این اعلان را نگه می‌داریم تا بدانید چه فرستادید.",
                parse_mode="html",
                link_preview=False,
            )
        except Exception:
            pass

    # ── Callback: view / delete ──
    @client.on(events.CallbackQuery(pattern=rb"^secure:(view|del):(.+)$"))
    async def _secure_cb(event: events.CallbackQuery.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        action = event.pattern_match.group(1).decode()
        token = event.pattern_match.group(2).decode()
        from bot.database import (
            get_secure_msg, mark_secure_viewed, delete_secure_msg,
        )
        info = await get_secure_msg(token)
        if not info:
            try:
                await event.answer("⌛️ این پیام منقضی شده یا حذف شده است.", alert=True)
            except Exception:
                pass
            return
        sender_id = info["sender_id"]
        target_id = info["target_id"]
        body = info["text"]
        clicker_id = event.sender_id

        if action == "del":
            if clicker_id != sender_id:
                try:
                    await event.answer("❌ فقط ارسال‌کننده می‌تواند حذف کند.", alert=True)
                except Exception:
                    pass
                return
            try:
                await event.delete()
            except Exception:
                pass
            try:
                await delete_secure_msg(token)
            except Exception:
                pass
            try:
                await event.answer("🗑 حذف شد")
            except Exception:
                pass
            return

        # view
        if clicker_id == target_id:
            # Deliver plaintext to target's Saved Messages (private, private chat to selfbot = their chat_id).
            try:
                await client.send_message(
                    target_id,
                    f"🔐 <b>پیام امن جدید</b>\n\n"
                    f"از طرف: <a href=\"tg://user?id={sender_id}\">ارسال‌کننده</a>\n\n"
                    f"{body}",
                    parse_mode="html",
                    link_preview=False,
                )
            except Exception as e:
                log.warning(f"[secure] dm to target failed: {e}")
                try:
                    await event.answer(
                        "⚠️ نتوانستم پیام را برای شما بفرستم. لطفاً اول یک‌بار به سلف‌بات پیام بدهید.",
                        alert=True,
                    )
                except Exception:
                    pass
                return
            try:
                await mark_secure_viewed(token)
            except Exception:
                pass
            # Notify sender
            try:
                await client.send_message(
                    sender_id,
                    f"👁 <b>پیام امن دیده شد</b>\n\n"
                    f"👤 گیرنده: <a href=\"tg://user?id={target_id}\">کاربر</a>\n"
                    f"💬 متن: <i>{body[:100]}</i>",
                    parse_mode="html",
                    link_preview=False,
                )
            except Exception:
                pass
            try:
                await event.answer("✅ پیام برای شما در Saved Messages ارسال شد.")
            except Exception:
                pass
            return

        if clicker_id == sender_id:
            # Show the message back to the sender via alert (only they see it)
            preview = body if len(body) <= 180 else body[:180] + "..."
            try:
                await event.answer(f"👁 متن پیام شما:\n\n{preview}", alert=True)
            except Exception:
                pass
            return

        # Anyone else
        try:
            await event.answer("🚫 این پیام برای شما نیست.", alert=True)
        except Exception:
            pass
