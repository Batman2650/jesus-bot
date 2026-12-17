"""Jesus Interaction plugin — `.جیزس روشن شو`.

When the owner sends `.جیزس روشن شو` inside a chat (group or private),
Jesus becomes an active MEMBER of that chat:
 • he answers questions addressed to him («جیزس ...») from anyone
 • the owner can give him a mission:
 - «با فلان کس دعوام شده ...» → fight mode
 - «با اعضای چت تعامل کن» → general mode
 • the owner always has priority and stops it with `.جیزس خاموش شو`

State is persisted in `user_config` so it survives restarts.
"""
import asyncio
import logging
import re
import time

from telethon import events

from selfbot.config import config
from selfbot.plugins import jesus_ai as _jai

log = logging.getLogger("selfbot.jesus_interact")
SIG = "🛡 Jesus Self | تعامل جیزس"

_ACTIVE = {} # owner_uid -> state dict
_SENT_IDS = {} # chat_id -> [msg ids sent by Jesus]
_LAST_REPLY = {} # chat_id -> last reply ts
_HANDLED = {} # chat_id -> set of handled message ids
_MIN_GAP = 2.5

INTERACT_SYSTEM = (
 "You are 'جیزس' (Jesus) — you are an active MEMBER of this Telegram chat. "
 "You are not a bot, not an assistant. You are a twenty-something Iranian guy in the chat.\n"
 "\n"
 "RULES:\n"
 "- Write in fluent colloquial Persian. Short, punchy, real chat style (1-3 lines).\n"
 "- NO family insults (ناموسی), NO explicit profanity, NO vulgar words. Ever.\n"
 "- Be sharp, sarcastic and witty instead. Tease and roast, but with clever words.\n"
 "- The OWNER of this selfbot is your best friend and has ABSOLUTE priority: "
 "never insult or disrespect him, always obey his instructions. He may tease you and you accept it playfully.\n"
 "- Other people: if they insult you or the owner, answer with sharp sarcasm (no family insults).\n"
 "- If someone asks a question, answer it directly.\n"
 "- Never say 'as an AI', never mention bots or models.\n"
 "- Use the chat context to understand who is talking to whom.\n"
)


# ── DB helpers ────────────────────────────────────────────────────
async def _ensure_columns():
 from bot.database import init_db, pool
 await init_db()
 async with pool.acquire() as conn:
  for col, decl in (
   ("jesus_interact_on", "INTEGER DEFAULT 0"),
   ("jesus_interact_chat", "BIGINT"),
   ("jesus_interact_mode", "TEXT"),
   ("jesus_interact_target", "BIGINT"),
   ("jesus_interact_target_name", "TEXT"),
  ):
   try:
    await conn.execute(f"ALTER TABLE user_config ADD COLUMN IF NOT EXISTS {col} {decl}")
   except Exception as e:
    log.debug(f"ALTER {col} failed: {e}")


async def _save(uid, st):
 await _ensure_columns()
 from bot.database import pool
 async with pool.acquire() as conn:
  await conn.execute(
   "INSERT INTO user_config (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", uid
  )
  await conn.execute(
   "UPDATE user_config SET jesus_interact_on=$1, jesus_interact_chat=$2, "
   "jesus_interact_mode=$3, jesus_interact_target=$4, jesus_interact_target_name=$5 "
   "WHERE user_id=$6",
   (1 if st.get("on") else 0), st.get("chat_id"), st.get("mode"),
   st.get("target_id"), st.get("target_name"), uid,
  )


async def _load(uid):
 await _ensure_columns()
 from bot.database import pool
 async with pool.acquire() as conn:
  row = await conn.fetchrow(
   "SELECT jesus_interact_on, jesus_interact_chat, jesus_interact_mode, "
   "jesus_interact_target, jesus_interact_target_name FROM user_config WHERE user_id=$1",
   uid,
  )
 if not row or not row["jesus_interact_on"]:
  return None
 return {
  "on": True,
  "chat_id": row["jesus_interact_chat"],
  "mode": row["jesus_interact_mode"] or "idle",
  "target_id": row["jesus_interact_target"],
  "target_name": row["jesus_interact_target_name"] or "",
  "owner_id": uid,
 }


# ── Small in-memory helpers ───────────────────────────────────────
def _mark_sent(chat_id, msg):
    try:
        mid = getattr(msg, "id", None)
        if mid:
            ids = _SENT_IDS.setdefault(chat_id, [])
            ids.append(mid)
            if len(ids) > 400:
                _SENT_IDS[chat_id] = ids[-400:]
    except Exception:
        pass


def _is_own(chat_id, mid):
    return mid in (_SENT_IDS.get(chat_id) or [])


def _active_for_chat(chat_id):
    for st in _ACTIVE.values():
        if st.get("on") and st.get("chat_id") == chat_id:
            return st
    return None


async def _say(client, chat_id, text):
    try:
        msg = await client.send_message(chat_id, text)
        _mark_sent(chat_id, msg)
        return msg
    except Exception:
        log.exception("[interact] send failed in chat %s", chat_id)
        return None


async def _resolve_target(client, event, text):
    # First, resolve the replied-to message.
    try:
        if getattr(event.message, "reply_to_msg_id", None):
            rep = await event.get_reply_message()
            if rep is not None and rep.sender_id:
                sender = await rep.get_sender()
                name = (
                    getattr(sender, "first_name", None)
                    or getattr(sender, "username", None)
                    or str(rep.sender_id)
                )
                return rep.sender_id, name
    except Exception:
        log.debug("[interact] reply target resolution failed", exc_info=True)

    # Then, resolve an explicitly mentioned username.
    match = re.search(r"@([A-Za-z][A-Za-z0-9_]{3,31})", text)
    if match:
        try:
            entity = await client.get_entity("@" + match.group(1))
            return (
                getattr(entity, "id", None),
                getattr(entity, "first_name", None)
                or getattr(entity, "username", None)
                or match.group(1),
            )
        except Exception:
            return None, match.group(1)

    # Finally, search recent chat participants by their displayed name.
    try:
        async for msg in client.iter_messages(event.chat_id, limit=25):
            if not msg.sender_id:
                continue
            try:
                sender = await msg.get_sender()
            except Exception:
                continue
            name = getattr(sender, "first_name", None) or ""
            if name and len(name) >= 2 and name in text:
                return msg.sender_id, name
    except Exception:
        log.debug("[interact] recent sender lookup failed", exc_info=True)

    return None, text[:40]


async def _jesus_reply(client, event, st, text):
    try:
        last = _LAST_REPLY.get(event.chat_id, 0)
        if time.time() - last < _MIN_GAP:
            return
        _LAST_REPLY[event.chat_id] = time.time()

        sender_name = "کاربر"
        try:
            sender = await event.get_sender()
            sender_name = (
                getattr(sender, "first_name", None)
                or getattr(sender, "username", None)
                or sender_name
            )
        except Exception:
            pass

        ctx_lines = []
        try:
            async for msg in client.iter_messages(event.chat_id, limit=12):
                msg_text = (msg.text or "").strip()
                if not msg_text:
                    continue
                if msg.out:
                    name = "تو (جیزس)"
                else:
                    try:
                        sender = await msg.get_sender()
                        name = getattr(sender, "first_name", None) or "کاربر"
                    except Exception:
                        name = "کاربر"
                ctx_lines.append(f"{name}: {msg_text[:200]}")
            ctx_lines.reverse()
        except Exception:
            log.debug("[interact] context collection failed", exc_info=True)

        owner_note = ""
        if st.get("mode") == "fight" and st.get("target_name"):
            owner_note = (
                f"\n[موضوع تعامل: {st.get('target_name')}. "
                "پاسخی کوتاه، هوشمندانه و محترمانه ارائه بده.]"
            )

        prompt = (
            "[گفتگوی اخیر این چت]\n"
            + "\n".join(ctx_lines)
            + f"\n\n[پیام جدید از {sender_name}]\n{text}\n\n"
            + "به عنوان عضوی از همین چت، کوتاه و خودمانی به فارسی پاسخ بده. "
            + "از توهین، تهدید و کلمات رکیک استفاده نکن."
            + owner_note
        )

        resp = await _jai.get_ai_response(prompt, system=INTERACT_SYSTEM)
        if not resp or resp.startswith("❌"):
            return

        resp = resp.strip()
        if len(resp) > 900:
            resp = resp[:900] + "..."

        try:
            msg = await event.reply(resp)
        except Exception:
            msg = await client.send_message(event.chat_id, resp)
        _mark_sent(event.chat_id, msg)
    except Exception:
        log.exception("[interact] reply failed")


# ── Registration ──────────────────────────────────────────────────
def register(client) -> None:
    p = config.PREFIX
    ep = re.escape(p)
    me_cache = {"id": None}

    async def _own_id():
        if me_cache["id"] is None:
            try:
                me = await client.get_me()
                me_cache["id"] = me.id
            except Exception:
                log.exception("[interact] could not resolve owner ID")
                return None
        return me_cache["id"]

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}جیزس\s+روشن\s+شو$"))
    async def cmd_on(event):
        uid = await _own_id()
        if uid is None:
            return

        st = {
            "on": True,
            "chat_id": event.chat_id,
            "mode": "idle",
            "target_id": None,
            "target_name": "",
            "owner_id": uid,
        }
        _ACTIVE[uid] = st

        try:
            await _save(uid, st)
        except Exception:
            log.exception("[interact] failed to save enabled state")

        txt = (
            "✅ <b>جیزس با موفقیت روشن شد</b>\n\n"
            "<blockquote>از این به بعد در همین چت فعال هستم و به پیام‌های مرتبط پاسخ می‌دهم.</blockquote>\n\n"
            "حالا بگو چه کاری برات انجام بدم؟ مثلاً:\n"
            "• «با فلان کس اختلاف دارم، کمکم کن پاسخ مناسبی بدهم»\n"
            "• «با اعضای چت تعامل کن»\n"
            "• «جواب سؤال‌های بچه‌ها رو بده»\n\n"
            f"برای خاموش کردن: <code>{p}جیزس خاموش شو</code>\n\n{SIG}"
        )
        try:
            await event.edit(txt, parse_mode="html")
        except Exception:
            log.debug("[interact] enable confirmation edit failed", exc_info=True)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}جیزس\s+خاموش\s+شو$"))
    async def cmd_off(event):
        uid = await _own_id()
        if uid is None:
            return

        st = _ACTIVE.get(uid)
        if st:
            st["on"] = False
            try:
                await _save(uid, st)
            except Exception:
                log.exception("[interact] failed to save disabled state")
            _ACTIVE.pop(uid, None)

        try:
            await event.edit("🔴 <b>جیزس خاموش شد.</b>", parse_mode="html")
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}جیزس\s+وضعیت$"))
    async def cmd_status(event):
        uid = await _own_id()
        if uid is None:
            return

        st = _ACTIVE.get(uid)
        if not st or not st.get("on"):
            txt = (
                "🔴 جیزس خاموش است.\n"
                "برای روشن کردن: <code>" + p + "جیزس روشن شو</code>"
            )
        else:
            mode = st.get("mode") or "idle"
            mode_fa = {
                "idle": "بی‌کار",
                "fight": "تعامل با هدف",
                "general": "تعامل عمومی",
            }.get(mode, mode)
            target = st.get("target_name") or "—"
            txt = (
                "🟢 <b>جیزس روشن است</b>\n"
                f"💬 چت: <code>{st.get('chat_id')}</code>\n"
                f"🎯 حالت: <b>{mode_fa}</b>\n"
                f"👤 هدف: <code>{target}</code>\n"
                f"برای خاموش کردن: <code>{p}جیزس خاموش شو</code>"
            )

        try:
            await event.edit(txt, parse_mode="html")
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True))
    async def _watch_outgoing(event):
        try:
            text = (event.raw_text or "").strip()
            if not text or text.startswith(p):
                return

            uid = await _own_id()
            if uid is None:
                return

            st = _ACTIVE.get(uid)
            if not st or not st.get("on"):
                return
            if event.chat_id != st.get("chat_id"):
                return
            if _is_own(event.chat_id, getattr(event.message, "id", None)):
                return

            low = text
            if any(k in low for k in (
                "تموم شد", "تمومه", "بسه", "بس کن", "کافیه", "ولش کن", "بیخیال"
            )):
                st["mode"] = "idle"
                st["target_id"] = None
                st["target_name"] = ""
                await _save(uid, st)
                await _say(client, event.chat_id, "باشه، فعلاً ساکت. هر وقت خواستی دوباره بگو.")
                return

            if any(k in low for k in (
                "تعامل کن", "تعامل", "با اعضا", "با بچه‌ها", "جواب همه"
            )):
                st["mode"] = "general"
                st["target_id"] = None
                st["target_name"] = ""
                await _save(uid, st)
                await _say(
                    client,
                    event.chat_id,
                    "باشه، با اعضای چت تعامل می‌کنم. هر کی «جیزس» بنویسه یا سؤال بپرسه جوابش رو می‌دم."
                )
                return

            if any(k in low for k in (
                "دعوا", "فحش", "فوش", "توهین", "جوابش", "بزن", "باهاش"
            )):
                tid, tname = await _resolve_target(client, event, text)
                st["mode"] = "fight"
                st["target_id"] = tid
                st["target_name"] = tname or text[:40]
                await _save(uid, st)
                await _say(
                    client,
                    event.chat_id,
                    f"متوجه شدم. در تعامل با {st['target_name']} محترمانه پاسخ می‌دهم."
                )
                return

            st["mode"] = "general"
            await _save(uid, st)
            resp = await _jai.get_ai_response(
                f"[دستور صاحب سلف]\n{text}\n\nبه عنوان جیزس عضو این چت، کوتاه و فارسی جواب بده.",
                system=INTERACT_SYSTEM,
            )
            if resp and not resp.startswith("❌"):
                await _say(client, event.chat_id, resp.strip()[:900])
        except Exception:
            log.exception("[interact] outgoing watch error")

    @client.on(events.NewMessage(incoming=True))
    async def _watch_incoming(event):
        try:
            st = _active_for_chat(event.chat_id)
            if not st:
                return

            text = (event.raw_text or "").strip()
            if not text or text.startswith(p):
                return

            sender = event.sender_id
            if not sender or sender == st.get("owner_id"):
                return

            low = text.lower()
            mentioned = ("جیزس" in text) or ("jesus" in low)
            reply_to = getattr(event.message, "reply_to_msg_id", None)
            reply_to_jesus = bool(reply_to and _is_own(event.chat_id, reply_to))
            mode = st.get("mode") or "idle"
            target_id = st.get("target_id")
            should_reply = False

            if mentioned or reply_to_jesus:
                should_reply = True
            elif mode == "fight" and target_id and sender == target_id:
                should_reply = True
            elif mode == "general":
                if "?" in text or "؟" in text:
                    should_reply = True
                elif any(k in text for k in (
                    "چطوری", "کیه", "چیه", "چنده", "نظرت چیه", "بگو", "کمکم کن", "سؤال"
                )):
                    should_reply = True

            if not should_reply:
                return

            mid = getattr(event.message, "id", None)
            handled = _HANDLED.setdefault(event.chat_id, set())
            if mid in handled:
                return
            handled.add(mid)
            if len(handled) > 500:
                _HANDLED[event.chat_id] = set(list(handled)[-300:])

            await _jesus_reply(client, event, st, text)
        except Exception:
            log.exception("[interact] incoming watch error")

    async def _bootstrap():
        try:
            for _ in range(30):
                try:
                    if client.is_connected():
                        break
                except Exception:
                    pass
                await asyncio.sleep(1)

            uid = await _own_id()
            if uid is None:
                return

            st = await _load(uid)
            if st and st.get("on"):
                _ACTIVE[uid] = st
                log.info("[jesus_interact] resumed in chat %s", st.get("chat_id"))
        except Exception:
            log.exception("[jesus_interact] bootstrap failed")

    try:
        asyncio.create_task(_bootstrap())
    except Exception:
        log.exception("[jesus_interact] could not schedule bootstrap")
