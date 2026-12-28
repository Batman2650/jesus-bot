"""Useless-chat filter plugin.

Scans the user's dialogs and finds chats that are strong candidates for being
"useless spam": low interaction, high unread count, ad-like keywords in the
last messages, long idle. The user then gets a message with inline buttons
per chat: Archive (mute + archive) or Delete (leave/delete).

Command:
  .آغاز فیلترینگ چت های بی کاربرد

Callbacks (received by the user's OWN Telethon client):
  uf_arc:<chat_id>   → mute + archive the chat
  uf_del:<chat_id>   → leave channel/group or delete private chat
"""
import logging
import re

from telethon import events
from telethon.tl.functions.account import UpdateNotifySettingsRequest
from telethon.tl.functions.channels import LeaveChannelRequest
from telethon.tl.functions.messages import DeleteChatUserRequest, DeleteHistoryRequest
from telethon.tl.types import InputPeerNotifySettings

from selfbot.config import config

log = logging.getLogger("selfbot.useless_filter")
SIG = "🧹 Jesus Self | فیلتر چت بی‌کاربرد"

# Ad / spam keyword patterns (Persian + English)
_SPAM_WORDS = [
    "تبلیغ", "فروش", "تخفیف", "حراج", "رایگان", "کسب درآمد", "درآمد",
    "پروژه", "دوره", "ثبت نام", "ثبت‌نام", "کد معرف", "اشتراک", "ویژه",
    "کلیک کنید", "لینک", "join", "channel", "promo", "discount", "sale",
    "free", "giveaway", "crypto", "airdrop", "sign up", "register",
    "sub", "subscribe", "click", "ad", "ads", "sponsored",
]


def _looks_like_spam(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    hits = sum(1 for w in _SPAM_WORDS if w in low)
    return hits >= 2


def _chat_badge(entity) -> str:
    """Return a short badge: کانال / گروه / پیوی."""
    try:
        from telethon.tl.types import Channel, Chat, User
        if isinstance(entity, Channel):
            if getattr(entity, "broadcast", False):
                return "📢 کانال"
            return "👥 گروه"
        if isinstance(entity, Chat):
            return "👥 گروه"
        if isinstance(entity, User):
            if getattr(entity, "bot", False):
                return "🤖 ربات"
            return "👤 پیوی"
    except Exception:
        pass
    return "❓"


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)

    # Per-user scan results: uid -> {chat_id: {title, badge, unread, reason, entity_type}}
    _SCAN = {}
    _SENT_MSG = {}  # uid -> message (to edit/refresh)

    async def _get_me_id():
        try:
            return (await client.get_me()).id
        except Exception:
            return None

    async def _scan_dialogs(uid: int):
        """Return a list of candidate dicts for useless chats."""
        results = []
        try:
            async for dialog in client.iter_dialogs():
                try:
                    ent = dialog.entity
                    # Skip Saved Messages / self
                    if dialog.id == uid or getattr(ent, "is_self", False):
                        continue
                    unread = int(getattr(dialog, "unread_count", 0) or 0)
                    msg = dialog.message
                    last_text = (getattr(msg, "message", None) or "") if msg else ""
                    last_ts = None
                    try:
                        last_ts = msg.date.timestamp() if msg and msg.date else None
                    except Exception:
                        last_ts = None
                    import time as _t
                    now = _t.time()
                    idle_days = int((now - last_ts) / 86400) if last_ts else 999

                    reasons = []
                    # Criteria 1: Ad-like keywords in the last message
                    if _looks_like_spam(last_text):
                        reasons.append("کلمات تبلیغاتی در آخرین پیام")
                    # Criteria 2: High unread but idle — classic useless channel
                    if unread >= 20 and idle_days >= 7:
                        reasons.append(f"{unread} پیام خوانده‌نشده و {idle_days} روز بی‌تحرک")
                    elif unread >= 50:
                        reasons.append(f"انبوه پیام خوانده‌نشده ({unread})")
                    # Criteria 3: Long idle (no interaction) + channel
                    is_channel = getattr(ent, "broadcast", False)
                    if is_channel and idle_days >= 14:
                        reasons.append(f"کانال با {idle_days} روز عدم بازدید")
                    # Criteria 4: Bot chats with high unread
                    if getattr(ent, "bot", False) and unread >= 10:
                        reasons.append("ربات با پیام‌های انبوه")

                    if not reasons:
                        continue
                    title = (getattr(ent, "title", None) or getattr(ent, "first_name", None)
                             or getattr(ent, "username", None) or str(dialog.id))
                    results.append({
                        "chat_id": dialog.id,
                        "title": title,
                        "badge": _chat_badge(ent),
                        "unread": unread,
                        "idle_days": idle_days,
                        "reason": "؛ ".join(reasons),
                        "is_channel": bool(is_channel),
                    })
                except Exception as e:
                    log.debug(f"[uf] dialog scan err: {e}")
        except Exception as e:
            log.warning(f"[uf] iter_dialogs failed: {e}")
        # Sort: most spammy first
        results.sort(key=lambda r: (r["unread"] + r["idle_days"]), reverse=True)
        return results

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}آغاز فیلترینگ چت های بی کاربرد$"))
    async def _start_filter(event: events.NewMessage.Event) -> None:
        uid = await _get_me_id()
        if not uid:
            return
        # Delete the command message as requested
        try:
            await event.delete()
        except Exception:
            pass
        # Progress message
        try:
            prog = await client.send_message("me", "🔍 در حال اسکن چت‌ها... لطفاً صبر کن.")
        except Exception:
            prog = None
        try:
            results = await _scan_dialogs(uid)
        except Exception as e:
            if prog:
                try:
                    await prog.edit(f"❌ خطا در اسکن: <code>{e}</code>", parse_mode="html")
                except Exception:
                    pass
            return
        if not results:
            if prog:
                try:
                    await prog.edit(
                        "✅ <b>هیچ چت بی‌کاربردی پیدا نشد!</b>\n\n"
                        "همه‌ی چت‌های تو فعال یا مهم هستن.\n\n" + SIG,
                        parse_mode="html",
                    )
                except Exception:
                    pass
            return
        _SCAN[uid] = {r["chat_id"]: r for r in results}
        # Build the list message
        lines = [
            "🧹 <b>فیلتر چت‌های بی‌کاربرد</b>\n",
            f"🔍 <b>{len(results)}</b> چت مشکوک پیدا شد.\n",
            "<blockquote>راهنما: برای هر چت دو دکمه هست — "
            "<b>📦 آرشیو</b> (سکوت + بایگانی) یا <b>🗑 حذف</b> (خروج/حذف کامل). "
            "دونه‌دونه انتخاب کن.</blockquote>\n",
            "━━━━━━━━━━━━━━━━━━",
        ]
        # Limit to 15 chats to keep the message manageable
        for r in results[:15]:
            lines.append(
                f"\n{r['badge']} <b>{r['title']}</b>\n"
                f"   📩 خوانده‌نشده: <b>{r['unread']}</b> | ⏳ {r['idle_days']} روز\n"
                f"   <i>علت: {r['reason']}</i>"
            )
        if len(results) > 15:
            lines.append(f"\n<i>... و {len(results) - 15} چت دیگر</i>")
        lines.append("\n" + SIG)
        text = "".join(lines)
        # Build inline keyboard — one row per chat: [name (noop)] [📦 archive] [🗑 delete]
        from telethon.tl.custom import Button as TLButton
        buttons = []
        for r in results[:15]:
            cid = r["chat_id"]
            short = (r["title"][:18] + "…") if len(r["title"]) > 18 else r["title"]
            buttons.append([
                TLButton.inline(f"{r['badge']} {short}", data=f"uf_show:{cid}".encode()),
                TLButton.inline("📦 آرشیو", data=f"uf_arc:{cid}".encode()),
                TLButton.inline("🗑 حذف", data=f"uf_del:{cid}".encode()),
            ])
        buttons.append([TLButton.inline("🔄 اسکن مجدد", data=b"uf_rescan")])
        try:
            if prog:
                await prog.delete()
        except Exception:
            pass
        try:
            msg = await client.send_message("me", text, parse_mode="html", buttons=buttons)
            _SENT_MSG[uid] = msg
        except Exception as e:
            log.warning(f"[uf] send list failed: {e}")

    # ── Callback handler ────────────────────────────────────────────────
    @client.on(events.CallbackQuery(pattern=rb"^uf_"))
    async def _on_cb(event):
        uid = event.sender_id
        data = event.data.decode("utf-8") if isinstance(event.data, bytes) else str(event.data)
        try:
            if data == "uf_rescan":
                await event.answer("🔄 اسکن مجدد...", alert=False)
                try:
                    await event.edit("🔍 در حال اسکن مجدد...")
                except Exception:
                    pass
                # Trigger a fresh scan in this chat
                try:
                    results = await _scan_dialogs(uid)
                except Exception:
                    results = []
                if not results:
                    try:
                        await event.edit("✅ <b>هیچ چت بی‌کاربردی پیدا نشد!</b>\n\n" + SIG, parse_mode="html")
                    except Exception:
                        pass
                    return
                _SCAN[uid] = {r["chat_id"]: r for r in results}
                lines = [
                    "🧹 <b>فیلتر چت‌های بی‌کاربرد (اسکن جدید)</b>\n",
                    f"🔍 <b>{len(results)}</b> چت مشکوک پیدا شد.\n",
                    "<blockquote>راهنما: 📦 آرشیو (سکوت + بایگانی) یا 🗑 حذف (خروج/حذف کامل).</blockquote>\n",
                    "━━━━━━━━━━━━━━━━━━",
                ]
                for r in results[:15]:
                    lines.append(
                        f"\n{r['badge']} <b>{r['title']}</b>\n"
                        f"   📩 خوانده‌نشده: <b>{r['unread']}</b> | ⏳ {r['idle_days']} روز\n"
                        f"   <i>علت: {r['reason']}</i>"
                    )
                lines.append("\n" + SIG)
                from telethon.tl.custom import Button as TLButton
                buttons = []
                for r in results[:15]:
                    cid = r["chat_id"]
                    short = (r["title"][:18] + "…") if len(r["title"]) > 18 else r["title"]
                    buttons.append([
                        TLButton.inline(f"{r['badge']} {short}", data=f"uf_show:{cid}".encode()),
                        TLButton.inline("📦 آرشیو", data=f"uf_arc:{cid}".encode()),
                        TLButton.inline("🗑 حذف", data=f"uf_del:{cid}".encode()),
                    ])
                buttons.append([TLButton.inline("🔄 اسکن مجدد", data=b"uf_rescan")])
                try:
                    await event.edit(" ".join(lines), parse_mode="html", buttons=buttons)
                except Exception:
                    pass
                return

            if data.startswith("uf_show:"):
                cid_s = data.split(":", 1)[1]
                r = _SCAN.get(uid, {}).get(int(cid_s))
                if not r:
                    await event.answer("این چت دیگر در لیست نیست.", alert=True)
                    return
                await event.answer(
                    f"{r['badge']} {r['title']}\n📩 خوانده‌نشده: {r['unread']}\n⏳ {r['idle_days']} روز\nعلت: {r['reason']}",
                    alert=True,
                )
                return

            if data.startswith("uf_arc:"):
                cid = int(data.split(":", 1)[1])
                try:
                    # Mute (forever) + archive
                    peer = await client.get_input_entity(cid)
                    await client(UpdateNotifySettingsRequest(
                        peer=peer,
                        settings=InputPeerNotifySettings(mute_until=2**31 - 1, show_previews=False),
                    ))
                    try:
                        from telethon.tl.functions.folders import EditPeerFoldersRequest
                        from telethon.tl.types import InputFolderPeer
                        await client(EditPeerFoldersRequest(folder_peers=[InputFolderPeer(peer=peer, folder_id=1)]))
                    except Exception:
                        # Fallback: archive via toggle dialog (Telethon helper)
                        try:
                            await client.edit_folder(cid, 1)
                        except Exception:
                            pass
                    await event.answer("📦 آرشیو + سکوت شد ✅")
                    # Update the message to mark done
                    try:
                        msg = event.message
                        if msg:
                            txt = (msg.message or "") + "\n\n✅ <b>آرشیو شد:</b> " + str(cid)
                            await event.edit(txt, parse_mode="html")
                    except Exception:
                        pass
                    _SCAN.get(uid, {}).pop(cid, None)
                except Exception as e:
                    await event.answer(f"❌ خطا: {e}", alert=True)
                return

            if data.startswith("uf_del:"):
                cid = int(data.split(":", 1)[1])
                try:
                    ent = await client.get_entity(cid)
                    from telethon.tl.types import Channel, Chat, User
                    if isinstance(ent, Channel):
                        # Channel or supergroup → leave
                        await client(LeaveChannelRequest(ent))
                    elif isinstance(ent, Chat):
                        # Small group → delete and leave
                        try:
                            await client(DeleteChatUserRequest(chat_id=ent.id, user_id=uid))
                        except Exception:
                            await client(DeleteHistoryRequest(peer=ent.id, max_id=0))
                    elif isinstance(ent, User):
                        # Private chat → delete history
                        await client(DeleteHistoryRequest(peer=ent.id, max_id=0))
                    else:
                        await client(DeleteHistoryRequest(peer=cid, max_id=0))
                    await event.answer("🗑 حذف شد ✅")
                    try:
                        msg = event.message
                        if msg:
                            txt = (msg.message or "") + "\n\n✅ <b>حذف شد:</b> " + str(cid)
                            await event.edit(txt, parse_mode="html")
                    except Exception:
                        pass
                    _SCAN.get(uid, {}).pop(cid, None)
                except Exception as e:
                    await event.answer(f"❌ خطا: {e}", alert=True)
                return
        except Exception as e:
            log.warning(f"[uf] cb error: {e}")
            try:
                await event.answer(f"خطا: {e}", alert=True)
            except Exception:
                pass
