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
from selfbot.plugins.jesus_ai import BASE_TONE

log = logging.getLogger("selfbot.jesus_interact")
SIG = "🛡 Jesus Self | تعامل جیزس"
_SIG_MARK = "🛡 Jesus Self"  # any message containing this is our own output
_ON_MSG_ID = {}  # (owner_uid, chat_id) -> id of the «جیزس روشن شد» message

_ACTIVE = {} # owner_uid -> state dict
_SENT_IDS = {} # (owner_uid, chat_id) -> [msg ids sent by Jesus]
_LAST_REPLY = {} # (owner_uid, chat_id) -> last reply ts
_HANDLED = {} # (owner_uid, chat_id) -> set of handled message ids
_MIN_GAP = 2.5

_DEFAULT_TTL = 2 * 3600  # default: interaction settings live 2 hours in Neon
_MAX_TTL = 24 * 3600     # maximum the owner may choose: 24 hours


def _is_expired(st) -> bool:
    exp = (st or {}).get("expires_at")
    try:
        return bool(exp and time.time() > float(exp))
    except Exception:
        return False

INTERACT_SYSTEM = (
    "You are جیزس (Jesus), an AI assistant in a Telegram chat. Answer accurately, clearly and respectfully."
    "\n"
    + BASE_TONE
    + _jai.BOT_KNOWLEDGE
)


def _sign(text: str) -> str:
    """Append the selfbot signature to every Jesus message."""
    t = (text or "").rstrip()
    if SIG in t:
        return t
    return (t + "\n\n" + SIG).strip()


def _build_system(st) -> str:
    """Build a dynamic system prompt from the current interaction state.

    The owner decides behaviour at runtime: fight target, whether family
    insults are allowed, and any free-form directive (e.g. «جواب بچه‌های
    گپ رو بده»). The AI must think for itself and follow the owner's
    directive instead of being limited to a few fixed commands.
    """
    st = st or {}
    parts = [INTERACT_SYSTEM]
    mode = st.get("mode") or "idle"
    if mode == "fight":
        tname = st.get("target_name") or "هدف"
        parts.append(
            f"\n[FIGHT / TARGET MODE — هدف: «{tname}»]\n"
            "Answer this person in the style the owner asked for. Follow the owner's exact wording "
            "and do not add insults or profanity unless the owner explicitly asked for them."
        )
    elif mode == "general":
        parts.append(
            "\n[GENERAL MODE]\n"
            "Interact with chat members as the owner asked. Answer anyone who mentions «جیزس» / «jesus» "
            "or replies to your messages, and anyone who asks a question."
        )
    directive = (st.get("owner_directive") or "").strip()
    if directive:
        parts.append(
            f"\n[OWNER DIRECTIVE — follow exactly, overrides defaults]\n{directive}"
        )
    return "\n".join(parts)


# ── DB helpers ────────────────────────────────────────────────────
async def _ensure_columns():
 import bot.database as _db
 await _db.init_db()
 async with _db.pool.acquire() as conn:
  for col, decl in (
   ("jesus_interact_on", "INTEGER DEFAULT 0"),
   ("jesus_interact_chat", "BIGINT"),
   ("jesus_interact_mode", "TEXT"),
   ("jesus_interact_target", "BIGINT"),
   ("jesus_interact_target_name", "TEXT"),
   ("jesus_interact_directive", "TEXT"),
   ("jesus_interact_family", "INTEGER DEFAULT 0"),
   ("jesus_interact_expires", "DOUBLE PRECISION"),
   ("jesus_interact_ttl", "DOUBLE PRECISION"),
   ("jesus_interact_convo_target", "BIGINT"),
   ("jesus_interact_convo_name", "TEXT"),
  ):
   try:
    await conn.execute(f"ALTER TABLE user_config ADD COLUMN IF NOT EXISTS {col} {decl}")
   except Exception as e:
    log.debug(f"ALTER {col} failed: {e}")


async def _save(uid, st):
 await _ensure_columns()
 from bot.database import pool
 ttl = float(st.get("ttl_seconds") or _DEFAULT_TTL)
 if ttl <= 0:
  ttl = _DEFAULT_TTL
 if ttl > _MAX_TTL:
  ttl = _MAX_TTL
 st["ttl_seconds"] = ttl
 st["expires_at"] = time.time() + ttl
 async with pool.acquire() as conn:
  await conn.execute(
   "INSERT INTO user_config (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", uid
  )
  await conn.execute(
   "UPDATE user_config SET jesus_interact_on=$1, jesus_interact_chat=$2, "
   "jesus_interact_mode=$3, jesus_interact_target=$4, jesus_interact_target_name=$5, "
   "jesus_interact_directive=$6, jesus_interact_family=$7, "
   "jesus_interact_expires=$8, jesus_interact_ttl=$9, "
   "jesus_interact_convo_target=$11, jesus_interact_convo_name=$12 "
   "WHERE user_id=$10",
   (1 if st.get("on") else 0), st.get("chat_id"), st.get("mode"),
   st.get("target_id"), st.get("target_name"),
   st.get("owner_directive") or "",
   (1 if st.get("allow_family_insults") else 0),
   float(st["expires_at"]), ttl,
   uid,
   st.get("convo_target_id"), st.get("convo_target_name") or "",
  )


async def _set_off(uid):
 """Persist the disabled flag for this self-bot owner without touching other users."""
 await _ensure_columns()
 from bot.database import pool
 async with pool.acquire() as conn:
  await conn.execute(
   "INSERT INTO user_config (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING",
   uid,
  )
  await conn.execute(
   "UPDATE user_config SET jesus_interact_on=0 WHERE user_id=$1",
   uid,
  )


async def _clear(uid):
 """Drop all interaction data for this owner so expired sessions don't bloat the DB."""
 await _ensure_columns()
 from bot.database import pool
 async with pool.acquire() as conn:
  await conn.execute(
   "UPDATE user_config SET jesus_interact_on=0, jesus_interact_chat=NULL, "
   "jesus_interact_mode=NULL, jesus_interact_target=NULL, "
   "jesus_interact_target_name=NULL, jesus_interact_directive=NULL, "
   "jesus_interact_family=0, jesus_interact_expires=NULL, jesus_interact_ttl=NULL, "
   "jesus_interact_convo_target=NULL, jesus_interact_convo_name=NULL "
   "WHERE user_id=$1",
   uid,
  )


async def _load(uid):
 await _ensure_columns()
 from bot.database import pool
 async with pool.acquire() as conn:
  row = await conn.fetchrow(
   "SELECT jesus_interact_on, jesus_interact_chat, jesus_interact_mode, "
   "jesus_interact_target, jesus_interact_target_name, jesus_interact_directive, "
   "jesus_interact_family, jesus_interact_expires, jesus_interact_ttl, "
   "jesus_interact_convo_target, jesus_interact_convo_name "
   "FROM user_config WHERE user_id=$1",
   uid,
  )
 if not row or not row["jesus_interact_on"]:
  return None
 exp = row["jesus_interact_expires"]
 if exp and time.time() > float(exp):
  await _clear(uid)
  return None
 return {
  "on": True,
  "chat_id": row["jesus_interact_chat"],
  "mode": row["jesus_interact_mode"] or "idle",
  "target_id": row["jesus_interact_target"],
  "target_name": row["jesus_interact_target_name"] or "",
  "owner_directive": row["jesus_interact_directive"] or "",
  "allow_family_insults": bool(row["jesus_interact_family"]),
  "ttl_seconds": float(row["jesus_interact_ttl"] or _DEFAULT_TTL),
  "expires_at": float(exp) if exp else (time.time() + _DEFAULT_TTL),
  "convo_target_id": row["jesus_interact_convo_target"],
  "convo_target_name": row["jesus_interact_convo_name"] or "",
  "owner_id": uid,
 }


# ── Small in-memory helpers ───────────────────────────────────────
def _mark_sent(owner_uid, chat_id, msg):
    try:
        mid = getattr(msg, "id", None)
        if mid:
            key = (owner_uid, chat_id)
            ids = _SENT_IDS.setdefault(key, [])
            ids.append(mid)
            if len(ids) > 400:
                _SENT_IDS[key] = ids[-400:]
    except Exception:
        pass


def _is_own(owner_uid, chat_id, mid):
    return mid in (_SENT_IDS.get((owner_uid, chat_id)) or [])


def _active_for_chat(owner_uid, chat_id):
    """Return only this owner's active state for the requested chat.

    Hard isolation: the state MUST belong to `owner_uid` (the selfbot owner
    whose client is handling the event). A state enabled by user A must never
    be used by user B's client.
    """
    st = _ACTIVE.get(owner_uid)
    if not st or not st.get("on"):
        return None
    if st.get("owner_id") not in (None, owner_uid):
        return None
    if st.get("chat_id") != chat_id or _is_expired(st):
        return None
    return st


async def _say(client, owner_uid, chat_id, text, reply_to=None):
    try:
        payload = _sign(text)
        if reply_to:
            try:
                msg = await client.send_message(chat_id, payload, reply_to=reply_to)
            except Exception:
                msg = await client.send_message(chat_id, payload)
        else:
            msg = await client.send_message(chat_id, payload)
        _mark_sent(owner_uid, chat_id, msg)
        return msg
    except Exception:
        log.exception("[interact] send failed in chat %s", chat_id)
        return None


async def _resolve_target(client, event, text):
    # First, resolve the replied-to message (but NEVER Jesus's own message).
    try:
        if getattr(event.message, "reply_to_msg_id", None):
            rep = await event.get_reply_message()
            if rep is not None and rep.sender_id and not getattr(rep, "out", False):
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


async def _summarize_chat(client, event, st, text=""):
    """Summarize the last 100 messages of this chat in a short clean paragraph."""
    try:
        lines = []
        async for m in client.iter_messages(event.chat_id, limit=100):
            t = (m.text or "").strip()
            if not t:
                continue
            if m.out:
                nm = "جیزس"
            else:
                try:
                    s = await m.get_sender()
                    nm = getattr(s, "first_name", None) or getattr(s, "username", None) or "کاربر"
                except Exception:
                    nm = "کاربر"
            lines.append(f"{nm}: {t[:200]}")
        lines.reverse()
        ctx = "\n".join(lines)[:8000]
        prompt = (
            "[گفتگوی ۱۰۰ پیام اخیر این گروه]\n" + ctx + "\n\n"
            "این گفتگو را در یک چکیدهٔ کوتاه، تمیز و روان فارسی (حداکثر ۵-۶ خط) خلاصه کن: "
            "موضوعات اصلی، تصمیم‌ها و نکات مهم. از جزئیات بی‌اهمیت و اسم‌بردن‌های تکراری پرهیز کن. "
            "فقط خلاصه را بنویس، بدون مقدمه و بدون لینک."
        )
        resp = await _jai.get_ai_response(prompt, system=_build_system(st), lang_source=text)
        if not resp or resp.startswith("❌"):
            resp = "نتونستم خلاصه رو بسازم."
        await _say(client, st.get("owner_id"), event.chat_id, resp.strip()[:1200])
    except Exception:
        log.exception("[interact] summarize failed")


async def _jesus_reply(client, event, st, text):
    try:
        gap = 0.8 if (st.get("mode") == "fight") else _MIN_GAP
        owner_uid = st.get("owner_id")
        scope = (owner_uid, event.chat_id)
        last = _LAST_REPLY.get(scope, 0)
        if time.time() - last < gap:
            return
        _LAST_REPLY[scope] = time.time()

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
        mode = st.get("mode") or "idle"
        if mode == "fight" and st.get("target_name"):
            fam = (
                "با فحش ناموسی"
                if st.get("allow_family_insults")
                else "بدون فحش ناموسی، با طعنه و کنایه تند"
            )
            owner_note = (
                f"\n\n[حالت دعوا — هدف: «{st.get('target_name')}»]\n"
                f"به پیام این شخص جواب بده؛ {fam}. تا وقتی صاحب سلف نگفته بسه ادامه بده."
            )
        elif mode == "general":
            owner_note = (
                "\n\n[حالت تعامل عمومی — به هر کس «جیزس» بنویسد یا سؤال بپرسد جواب بده.]"
            )
        if st.get("owner_directive"):
            owner_note += f"\n\n[دستور صاحب سلف: {st['owner_directive']}]"

        # ── 1-hour per-person memory (DB-backed, isolated per owner+sender) ──
        _mem_txt = ""
        _sender_id = getattr(event, "sender_id", None)
        try:
            from bot.database import jesus_memory_get
            _prev = await jesus_memory_get(owner_uid, _sender_id, ttl_seconds=3600)
            if _prev:
                _ml = ["[گفتگوی قبلی این شخص با تو — اگر مرتبط بود استفاده کن]"]
                for _m in _prev[-8:]:
                    _r = "کاربر" if _m["role"] == "user" else "جیزس"
                    _ml.append(f"{_r}: {_m['content']}")
                _mem_txt = "\n".join(_ml) + "\n\n"
        except Exception:
            pass

        prompt = (
            _mem_txt
            + "[گفتگوی اخیر این چت]\n"
            + "\n".join(ctx_lines)
            + f"\n\n[پیام جدید از {sender_name}]\n{text}\n\n"
            + "به عنوان عضوی از همین چت، دقیق، حساب‌شده و مؤدب به فارسی پاسخ بده. "
            + "اگر سؤال نیاز به توضیح دارد، کوتاه و روشن توضیح بده؛ از حرف‌های بی‌ربط، شوخی‌های بی‌مورد و لحن بچگانه پرهیز کن."
            + owner_note
        )

        # Inject permanent notes so Jesus follows the owner's saved rules in chat.
        try:
            from bot.database import get_jesus_notes
            _notes = await get_jesus_notes(st.get("owner_id"))
            if _notes:
                _nt = "\n\n[یادداشت‌های دائمی صاحب سلف — همیشه رعایت کن]\n" + "\n".join(f"• {n['text']}" for n in _notes[:50])
                prompt += _nt
        except Exception:
            pass
        resp = await _jai.get_ai_response(prompt, system=_build_system(st))
        if not resp or resp.startswith("❌"):
            return

        resp = resp.strip()
        if len(resp) > 900:
            resp = resp[:900] + "..."
        resp = _sign(resp)

        try:
            msg = await event.reply(resp)
        except Exception:
            msg = await client.send_message(event.chat_id, resp)
        _mark_sent(st.get("owner_id"), event.chat_id, msg)

        # Persist this exchange to the 1-hour DB memory for this person.
        try:
            from bot.database import jesus_memory_append
            await jesus_memory_append(owner_uid, _sender_id, "user", text)
            await jesus_memory_append(owner_uid, _sender_id, "assistant", resp)
        except Exception:
            pass
    except Exception:
        log.exception("[interact] reply failed")


async def _fight_first_attack(client, event, st, owner_text):
    """Immediately reply to the target/third-party's last message.

    Works for both fight mode (aggressive reply) and third-party conversation
    mode (enter the conversation and continue the topic).
    """
    _is_fight = (st.get("mode") == "fight")
    tid = st.get("target_id") or st.get("convo_target_id")
    tname = st.get("target_name") or st.get("convo_target_name") or "هدف"
    target_msg = None
    if tid:
        try:
            async for m in client.iter_messages(event.chat_id, limit=30):
                if m.sender_id == tid and not m.out:
                    target_msg = m
                    break
        except Exception:
            target_msg = None
    if target_msg is None:
        return
    try:
        if _is_fight:
            _act = "همین حالا یک پاسخ تند و کوتاه به این پیام بده."
        else:
            _act = (
                "صاحب سلف روی این پیام ریپلای کرده و می‌خواهد تو وارد این مکالمه بشوی. "
                "به همین شخص پاسخ بده، موضوع را ادامه بده و طبیعی گفتگو کن."
            )
        prompt = (
            f"[دستور صاحب سلف]\n{owner_text}\n\n"
            f"[پیام آخر «{tname}»]\n{(target_msg.raw_text or '')[:300]}\n\n"
            + _act
        )
        try:
            from bot.database import get_jesus_notes
            _notes = await get_jesus_notes(st.get("owner_id"))
            if _notes:
                prompt += "\n\n[یادداشت‌های دائمی صاحب سلف — رعایت کن]\n" + "\n".join(f"• {n['text']}" for n in _notes[:50])
        except Exception:
            pass
        resp = await _jai.get_ai_response(prompt, system=_build_system(st), lang_source=owner_text)
        if not resp or resp.startswith("❌"):
            return
        resp = _sign(resp.strip()[:900])
        try:
            msg = await client.send_message(event.chat_id, resp, reply_to=target_msg.id)
        except Exception:
            msg = await client.send_message(event.chat_id, resp)
        _mark_sent(st.get("owner_id"), event.chat_id, msg)
    except Exception:
        log.exception("[interact] first attack failed")


# ── Registration ──────────────────────────────────────────────────
def register(client, owner_id: int | None = None) -> None:
    p = config.PREFIX
    ep = re.escape(p)
    owner_id = int(owner_id) if owner_id is not None else None
    me_cache = {"id": None}

    async def _own_id():
        if owner_id is not None:
            return owner_id
        if me_cache["id"] is None:
            try:
                me = await client.get_me()
                me_cache["id"] = me.id
            except Exception:
                log.exception("[interact] could not resolve owner ID")
                return None
        return me_cache["id"]

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}جیزس\s+(?:تعامل|روشن(?:\s+شو)?)$"))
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
            "owner_directive": "",
            "allow_family_insults": False,
            "ttl_seconds": _DEFAULT_TTL,
            "expires_at": time.time() + _DEFAULT_TTL,
            "convo_target_id": None,
            "convo_target_name": "",
            "owner_id": uid,
        }
        try:
            await _save(uid, st)
        except Exception:
            log.exception("[interact] failed to save enabled state")
            try:
                await event.edit("❌ تنظیمات جیزس در دیتابیس ذخیره نشد؛ قابلیت روشن نشد.", parse_mode="html")
            except Exception:
                pass
            return
        _ACTIVE[uid] = st
        try:
            _ON_MSG_ID[(uid, event.chat_id)] = getattr(event.message, "id", None)
        except Exception:
            pass

        _ttl_h = int(float(st.get("ttl_seconds") or _DEFAULT_TTL) // 3600) or 2
        txt = (
            "✅ <b>تعامل جیزس روشن شد.</b>\n\n"
            "<blockquote>از این به بعد فقط به کسانی جواب می‌دم که از دستور <code>" + p + "جیزس تعامل</code> استفاده کنن یا روی پیام‌های جیزس ریپلای کنن.\n"
            "روی همین پیام ریپلای کن و بگو چیکار کنم؛ دقیقاً همون رو در همین چت اجرا می‌کنم — بدون اضافه‌گویی.\n"
            f"دستورت تا <b>{_ttl_h} ساعت</b> یادم می‌مونه.</blockquote>\n\n"
            "مثال:\n"
            "• «به همه فحش مودبانه بده»\n"
            "• «با اعضای چت تعامل کن»\n"
            "• «به @user بگو ...»\n\n"
            f"📝 <b>یادداشت دائمی جیزس (همیشگی، نه {_ttl_h} ساعته):</b>\n"
            f"<code>{p}جیزس یادت باشه در جواب سلام بگو علیک</code>\n"
            f"<code>{p}جیزس به خاطر داشته باش ...</code>\n"
            f"<code>{p}یادداشت جیزس</code> — دیدن یادداشت‌ها\n"
            f"<code>{p}حذف یادداشت جیزس 1</code> — حذف یادداشت\n\n"
            f"برای خاموش کردن: <code>{p}جیزس خاموش شو</code>\n\n{SIG}"
        )
        try:
            await event.edit(txt, parse_mode="html")
        except Exception:
            log.debug("[interact] enable confirmation edit failed", exc_info=True)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}جیزس\s+(?:خاموش(?:\s+شو)?|خفه\s*شو|بیخیال|قطع|بس)$"))
    async def cmd_off(event):
        uid = await _own_id()
        if uid is None:
            return

        st = _ACTIVE.get(uid)
        try:
            if st:
                st["on"] = False
            await _clear(uid)
        except Exception:
            log.exception("[interact] failed to save disabled state")
            try:
                await _set_off(uid)
            except Exception:
                log.exception("[interact] failed to persist disabled flag")
                try:
                    await event.edit("⚠️ خاموش‌سازی در دیتابیس ثبت نشد؛ دوباره تلاش کن.", parse_mode="html")
                except Exception:
                    pass
                return
        _ACTIVE.pop(uid, None)
        try:
            _ON_MSG_ID.pop((uid, event.chat_id), None)
        except Exception:
            pass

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
        if not st:
            try:
                st = await _load(uid)
                if st:
                    _ACTIVE[uid] = st
            except Exception:
                log.exception("[interact] failed to load status from database")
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
            rem = ""
            exp = st.get("expires_at")
            if exp:
                left = max(0, int(float(exp) - time.time()))
                rem = f"⏳ زمان باقیمانده: <b>{left // 3600} ساعت و {(left % 3600) // 60} دقیقه</b>\n"
            txt = (
                "🟢 <b>جیزس روشن است</b>\n"
                f"💬 چت: <code>{st.get('chat_id')}</code>\n"
                f"🎯 حالت: <b>{mode_fa}</b>\n"
                f"👤 هدف: <code>{target}</code>\n"
                f"{rem}"
                f"برای خاموش کردن: <code>{p}جیزس خاموش شو</code>"
            )

        try:
            await event.edit(txt, parse_mode="html")
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}جیزس\s+مدت(?:\s+شخصیت)?\s+(\d+(?:\.\d+)?)\s*(?:ساعت)?$"))
    async def cmd_ttl(event):
        uid = await _own_id()
        if uid is None:
            return
        hours = float(event.pattern_match.group(1))
        if hours <= 0:
            hours = 2.0
        if hours > 24:
            hours = 24.0
        st = _ACTIVE.get(uid)
        if not st:
            try:
                st = await _load(uid)
                if st:
                    _ACTIVE[uid] = st
            except Exception:
                log.exception("[interact] failed to load TTL state from database")
        if not st or not st.get("on"):
            await event.edit("⚠️ اول جیزس رو با <code>" + p + "جیزس روشن شو</code> روشن کن.", parse_mode="html")
            return
        st["ttl_seconds"] = hours * 3600
        await _save(uid, st)
        await event.edit(
            f"✅ مدت ذخیره شخصیت روی <b>{hours:g} ساعت</b> تنظیم شد (حداکثر ۲۴ ساعت).",
            parse_mode="html",
        )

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
            try:
                if int(st.get("owner_id") or 0) not in (0, int(uid)):
                    return
            except Exception:
                pass
            if _is_expired(st):
                try:
                    await _clear(uid)
                except Exception:
                    log.exception("[interact] failed to persist expired state")
                _ACTIVE.pop(uid, None)
                log.info("[interact] interaction expired for uid=%s", uid)
                return
            if event.chat_id != st.get("chat_id"):
                return
            # HARD GUARD: never treat our own signed output as an owner directive.
            # This is what caused the Jesus↔Jesus reply loop.
            if _SIG_MARK in text:
                return
            try:
                if _jai._is_jesus_msg(uid, event.chat_id, getattr(event.message, "id", None)):
                    return
            except Exception:
                pass
            if _is_own(uid, event.chat_id, getattr(event.message, "id", None)):
                return

            # Owner asked for a chat summary → summarize last 100 messages.
            _low_sum_o = text.lower()
            if any(k in _low_sum_o for k in ("خلاصه چت", "خلاصهٔ چت", "خلاصه گپ", "خلاصهٔ گپ", "خلاصه گروه", "خلاصهٔ گروه", "خلاصه بده", "summary")):
                await _summarize_chat(client, event, st, text)
                return

            # Owner replied to the «جیزس روشن شد» message → the reply IS the task.
            _rep_id = getattr(event.message, "reply_to_msg_id", None)
            _on_id = _ON_MSG_ID.get((uid, event.chat_id))
            if _rep_id and _on_id and int(_rep_id) == int(_on_id):
                st["owner_directive"] = text
                try:
                    await _save(uid, st)
                except Exception:
                    log.exception("[interact] failed to save directive from enable-reply")
                _ttl_h = int(float(st.get("ttl_seconds") or _DEFAULT_TTL) // 3600) or 2
                await _say(
                    client, uid, event.chat_id,
                    f"باشه، یادم موند ({_ttl_h} ساعت). حالا اجراش می‌کنم.",
                )
                return

            low = text.lower()
            # ── THIRD-PARTY CONVERSATION ──────────────────────────────
            # If the owner replies to SOMEONE ELSE's message, Jesus enters
            # that conversation: he replies to that person and keeps the
            # topic going when they reply again.
            try:
                _rtid = getattr(event.message, "reply_to_msg_id", None)
                if _rtid:
                    _rt_msg = await event.get_reply_message()
                    if _rt_msg is not None and not getattr(_rt_msg, "out", False) \
                            and not _is_own(uid, event.chat_id, _rt_msg.id):
                        _rt_sender = await _rt_msg.get_sender()
                        if _rt_sender is not None and not getattr(_rt_sender, "is_self", False):
                            _rt_name = (
                                getattr(_rt_sender, "first_name", None)
                                or getattr(_rt_sender, "username", None)
                                or "کاربر"
                            )
                            st["convo_target_id"] = _rt_msg.sender_id
                            st["convo_target_name"] = _rt_name
                            if st.get("mode") == "idle":
                                st["mode"] = "general"
                            st["owner_directive"] = text
                            await _save(uid, st)
                            # Immediately engage: answer the third party's message.
                            await _fight_first_attack(client, event, st, text)
                            return
            except Exception:
                log.debug("[interact] third-party reply handling failed", exc_info=True)

            # The owner's message IS the directive. Do not guess a mode from
            # loose keywords (that caused «به همه فحش مودبانه بده» to become a
            # forced 'ناموسی' fight). Only switch to fight mode when the owner
            # explicitly names a target together with a fight verb.
            st["owner_directive"] = text

            if any(k in low for k in (
                "تموم شد", "تمومه", "بسه", "بس کن", "کافیه", "ولش کن", "بیخیال",
                "خاموش", "ساکت شو", "دست نگه دار",
            )):
                st["mode"] = "idle"
                st["target_id"] = None
                st["target_name"] = ""
                st["owner_directive"] = ""
                await _save(uid, st)
                await _say(client, uid, event.chat_id, "باشه، فعلاً ساکت. هر وقت خواستی دوباره بگو.")
                return

            _fight_verb = any(k in low for k in (
                "دعوا", "اختلاف", "درگیر", "بزن", "پاره‌ش", "پاره اش", "جوابش رو بده",
            ))
            if _fight_verb:
                tid, tname = await _resolve_target(client, event, text)
                if tid:
                    st["mode"] = "fight"
                    st["target_id"] = tid
                    st["target_name"] = tname or text[:40]
                    await _save(uid, st)
                    await _fight_first_attack(client, event, st, text)
                    return

            if any(k in low for k in (
                "تعامل کن", "با اعضا", "با بچه‌ها", "جواب همه", "جواب بچه",
                "جواب بقیه", "جواب سوال", "جواب بده",
            )):
                st["mode"] = "general"
                st["target_id"] = None
                st["target_name"] = ""
                await _save(uid, st)
                return

            # Any other owner message = free-form directive; the AI follows it
            # literally. Save it and let it act on the next message. No extra
            # chatter is sent by the bot itself.
            await _save(uid, st)
        except Exception:
            log.exception("[interact] outgoing watch error")

    @client.on(events.NewMessage(incoming=True))
    async def _watch_incoming(event):
        try:
            uid = await _own_id()
            if uid is None:
                return

            cached = _ACTIVE.get(uid)
            if cached and cached.get("on") and _is_expired(cached):
                try:
                    await _clear(uid)
                except Exception:
                    log.exception("[interact] failed to persist expired state")
                _ACTIVE.pop(uid, None)
                return

            st = _active_for_chat(uid, event.chat_id)
            if not st:
                return
            # Extra isolation guard: only act if this state was enabled by
            # THIS client's owner (never on behalf of another bot user).
            try:
                if int(st.get("owner_id") or 0) != int(uid):
                    return
            except Exception:
                pass

            text = (event.raw_text or "").strip()
            if not text or text.startswith(p):
                return
            # Never react to our own signed output (e.g. forwarded/copied).
            if _SIG_MARK in text:
                return

            sender = event.sender_id
            # Summary request: «خلاصه چت» / «خلاصه گپ» / «خلاصه گروه» / «summary»
            _low_sum = text.lower()
            if any(k in _low_sum for k in ("خلاصه چت", "خلاصهٔ چت", "خلاصه گپ", "خلاصهٔ گپ", "خلاصه گروه", "خلاصهٔ گروه", "خلاصه بده", "summary")):
                await _summarize_chat(client, event, st, text)
                return
            if not sender or sender == st.get("owner_id"):
                return

            low = text.lower()
            # Interaction is intentionally SEPARATE from the normal `.جیزس` AI chat.
            # A third person must explicitly use the command `.جیزس تعامل` (or
            # reply to a Jesus message) to get an interaction reply — merely
            # writing the word «جیزس» does NOT trigger it.
            _uses_interact_cmd = bool(re.match(
                rf"^{ep}جیزس\s+تعامل(?:\s|$)", text
            ))
            reply_to = getattr(event.message, "reply_to_msg_id", None)
            reply_to_jesus = bool(reply_to and _is_own(uid, event.chat_id, reply_to))
            mode = st.get("mode") or "idle"
            target_id = st.get("target_id")
            convo_target = st.get("convo_target_id")
            should_reply = False

            if _uses_interact_cmd:
                # Strip the command itself before passing the rest to the AI.
                text = re.sub(rf"^{ep}جیزس\s+تعامل\s*", "", text).strip() or text
                should_reply = True
            elif reply_to_jesus:
                # Replying to a Jesus message continues the conversation.
                should_reply = True
            elif mode == "fight":
                # Target lock: reply to EVERYTHING from the target,
                # and also whenever the target's name is mentioned.
                tname = st.get("target_name") or ""
                if (target_id and sender == target_id) or (
                    tname and len(tname) >= 2 and tname in text
                ):
                    should_reply = True
            elif mode == "general":
                # Third-party continuation: if the owner entered a conversation
                # with this person, keep talking to them and continue the topic.
                if convo_target and sender == convo_target:
                    should_reply = True
                elif "?" in text or "؟" in text:
                    should_reply = True
                elif any(k in text for k in (
                    "چطوری", "کیه", "چیه", "چنده", "نظرت چیه", "بگو", "کمکم کن", "سؤال"
                )):
                    should_reply = True

            if not should_reply:
                return

            # In idle mode (no directive yet) stay completely silent — no
            # unsolicited chatter.
            if mode == "idle":
                return

            mid = getattr(event.message, "id", None)
            scope = (uid, event.chat_id)
            handled = _HANDLED.setdefault(scope, set())
            if mid in handled:
                return
            handled.add(mid)
            if len(handled) > 500:
                _HANDLED[scope] = set(list(handled)[-300:])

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
