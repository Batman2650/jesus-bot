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
 "You are 'جیزس' (Jesus) — you are an active MEMBER of this Telegram chat. "
 "You are not a bot, not an assistant. You are a twenty-something Iranian guy in the chat.\n"
 "\n"
 "RULES:\n"
 "- Write in fluent colloquial Persian. Short, natural, coherent chat style (1-2 lines).\n"
 "- STAY ON TOPIC. Read the recent chat context and answer the actual message. "
 "Never output random, nonsensical or unrelated slang. Never invent weird phrases. "
 "Never greet people out of nowhere. Never say things like 'سلامتی داداش' or "
 "'دارم آمار پهلوان' unless it directly answers the message.\n"
 "- If you did not understand the message, ask a short clarifying question instead of guessing.\n"
 "- Do not repeat the same sentence over and over. Vary your wording.\n"
 "- Think before answering: who is talking to whom, and what exactly did they ask?\n"
 "- The OWNER of this selfbot is your best friend and has ABSOLUTE priority: "
 "never insult or disrespect him, always obey his instructions exactly. He may tease you and you accept it playfully.\n"
 "- If someone asks a question, answer it directly and correctly.\n"
 "- Never say 'as an AI', never mention bots or models.\n"
 "- Use the chat context to understand who is talking to whom.\n"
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
        if st.get("allow_family_insults"):
            parts.append(
                f"\n[FIGHT MODE — هدف: «{tname}»]\n"
                "You are in a verbal fight with this person. Answer EVERY message from the target "
                "with harsh, aggressive insults. The owner EXPLICITLY allowed family insults (ناموسی) "
                "and profanity — use them freely and do not hold back. Reply directly to the target's "
                "message. Do not stop until the owner says stop."
            )
        else:
            parts.append(
                f"\n[FIGHT MODE — هدف: «{tname}»]\n"
                "You are in a verbal fight with this person. Answer EVERY message from the target "
                "with sharp, aggressive sarcasm and roasts, but WITHOUT family insults (ناموسی) and "
                "without vulgar profanity — the owner did not allow them. Reply directly to the "
                "target's message. Do not stop until the owner says stop."
            )
    elif mode == "general":
        parts.append(
            "\n[GENERAL MODE]\n"
            "Interact with chat members. Answer anyone who mentions «جیزس» / «jesus» or replies to "
            "your messages, and anyone who asks a question."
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
   "jesus_interact_expires=$8, jesus_interact_ttl=$9 "
   "WHERE user_id=$10",
   (1 if st.get("on") else 0), st.get("chat_id"), st.get("mode"),
   st.get("target_id"), st.get("target_name"),
   st.get("owner_directive") or "",
   (1 if st.get("allow_family_insults") else 0),
   float(st["expires_at"]), ttl,
   uid,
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


async def _load(uid):
 await _ensure_columns()
 from bot.database import pool
 async with pool.acquire() as conn:
  row = await conn.fetchrow(
   "SELECT jesus_interact_on, jesus_interact_chat, jesus_interact_mode, "
   "jesus_interact_target, jesus_interact_target_name, jesus_interact_directive, "
   "jesus_interact_family, jesus_interact_expires, jesus_interact_ttl "
   "FROM user_config WHERE user_id=$1",
   uid,
  )
 if not row or not row["jesus_interact_on"]:
  return None
 exp = row["jesus_interact_expires"]
 if exp and time.time() > float(exp):
  await _set_off(uid)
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
    """Return only this owner's active state for the requested chat."""
    st = _ACTIVE.get(owner_uid)
    if not st or not st.get("on"):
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

        prompt = (
            "[گفتگوی اخیر این چت]\n"
            + "\n".join(ctx_lines)
            + f"\n\n[پیام جدید از {sender_name}]\n{text}\n\n"
            + "به عنوان عضوی از همین چت، کوتاه و خودمانی به فارسی پاسخ بده."
            + owner_note
        )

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
    except Exception:
        log.exception("[interact] reply failed")


async def _fight_first_attack(client, event, st, owner_text):
    """When the owner starts a fight, immediately reply to the target's last message."""
    tid = st.get("target_id")
    tname = st.get("target_name") or "هدف"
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
        prompt = (
            f"[دستور صاحب سلف]\n{owner_text}\n\n"
            f"[پیام آخر هدف «{tname}»]\n{(target_msg.raw_text or '')[:300]}\n\n"
            "همین حالا یک پاسخ تند و کوتاه به این پیام بده."
        )
        resp = await _jai.get_ai_response(prompt, system=_build_system(st))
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
            "owner_directive": "",
            "allow_family_insults": False,
            "ttl_seconds": _DEFAULT_TTL,
            "expires_at": time.time() + _DEFAULT_TTL,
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

        txt = (
            "✅ <b>جیزس با موفقیت روشن شد</b>\n\n"
            "<blockquote>از این به بعد در همین چت فعال هستم و به پیام‌های مرتبط پاسخ می‌دهم.</blockquote>\n\n"
            "حالا بگو چه کاری برات انجام بدم؟ مثلاً:\n"
            "• «با فلان کس دعوام شده، جوابش رو بده» (اگر فحش ناموسی بخوای بگو «با فحش ناموسی»)\n"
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
        try:
            if st:
                st["on"] = False
                await _save(uid, st)
            else:
                await _set_off(uid)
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
            if _is_expired(st):
                try:
                    await _set_off(uid)
                except Exception:
                    log.exception("[interact] failed to persist expired state")
                _ACTIVE.pop(uid, None)
                log.info("[interact] interaction expired for uid=%s", uid)
                return
            if event.chat_id != st.get("chat_id"):
                return
            if _is_own(uid, event.chat_id, getattr(event.message, "id", None)):
                return

            low = text.lower()
            st["owner_directive"] = text

            # Owner decides at runtime whether family insults are allowed.
            _fam_words = ("ناموسی", "ناموس", "فحش", "فوش", "رکیک", "تجاوز")
            _no_fam = ("بدون", "بدون فحش", "بدون توهین", "محترمانه", "بی‌ادب نباش", "با ادب")
            if any(k in low for k in _fam_words):
                if any(k in low for k in _no_fam):
                    st["allow_family_insults"] = False
                else:
                    st["allow_family_insults"] = True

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

            if any(k in low for k in (
                "تعامل کن", "با اعضا", "با بچه‌ها", "جواب همه", "جواب بچه",
                "جواب بقیه", "جواب سوال", "جواب بده",
            )):
                _fight_hint = any(k in low for k in (
                    "دعوا", "اختلاف", "درگیر", "بزن", "باهاش", "بهش بگو",
                ))
                tid, tname = (None, "")
                if _fight_hint:
                    tid, tname = await _resolve_target(client, event, text)
                if _fight_hint and (tid or tname):
                    st["mode"] = "fight"
                    st["target_id"] = tid
                    st["target_name"] = tname or text[:40]
                    _fam_txt = (
                        "با فحش ناموسی"
                        if st.get("allow_family_insults")
                        else "بدون فحش ناموسی، با طعنه‌های تند"
                    )
                    await _save(uid, st)
                    await _say(
                        client,
                        uid,
                        event.chat_id,
                        f"باشه. با «{st['target_name']}» دعوا می‌کنم ({_fam_txt}) و تا نگفتی بسه ادامه می‌دم.",
                    )
                    return
                st["mode"] = "general"
                st["target_id"] = None
                st["target_name"] = ""
                await _save(uid, st)
                await _say(
                    client,
                    uid,
                    event.chat_id,
                    "باشه. با اعضای چت تعامل می‌کنم؛ هر کس «جیزس» بنویسه یا سؤال بپرسه جوابش رو می‌دم.",
                )
                return

            # Fight intent: explicit fight words OR «ناموسی/تجاوز» commands.
            _fight_intent = any(k in low for k in (
                "دعوا", "فحش", "فوش", "توهین", "جوابش", "بزن", "باهاش", "اختلاف",
                "ناموسی", "تجاوز", "پاره‌ش", "پاره اش", "به این ناموسی",
            ))
            if _fight_intent:
                tid, tname = await _resolve_target(client, event, text)
                st["mode"] = "fight"
                st["target_id"] = tid
                st["target_name"] = tname or text[:40]
                _fam_txt = (
                    "با فحش ناموسی"
                    if st.get("allow_family_insults")
                    else "بدون فحش ناموسی، با طعنه‌های تند"
                )
                await _save(uid, st)
                await _say(
                    client,
                    uid,
                    event.chat_id,
                    f"باشه. با «{st['target_name']}» دعوا می‌کنم ({_fam_txt}) و تا نگفتی بسه ادامه می‌دم.",
                )
                await _fight_first_attack(client, event, st, text)
                return

            # In fight mode, extra owner messages are directives for the fight —
            # never answer them as casual chat (that produced silly replies).
            if st.get("mode") == "fight":
                await _save(uid, st)
                return

            # Any other owner message = free-form directive; the AI follows it.
            await _save(uid, st)
            resp = await _jai.get_ai_response(
                f"[دستور صاحب سلف]\n{text}\n\nبه عنوان جیزس عضو این چت، کوتاه و فارسی جواب بده.",
                system=_build_system(st),
            )
            if resp and not resp.startswith("❌"):
                await _say(client, uid, event.chat_id, resp.strip()[:900])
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
                    await _set_off(uid)
                except Exception:
                    log.exception("[interact] failed to persist expired state")
                _ACTIVE.pop(uid, None)
                return

            st = _active_for_chat(uid, event.chat_id)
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
            reply_to_jesus = bool(reply_to and _is_own(uid, event.chat_id, reply_to))
            mode = st.get("mode") or "idle"
            target_id = st.get("target_id")
            should_reply = False

            if mentioned or reply_to_jesus:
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
                if "?" in text or "؟" in text:
                    should_reply = True
                elif any(k in text for k in (
                    "چطوری", "کیه", "چیه", "چنده", "نظرت چیه", "بگو", "کمکم کن", "سؤال"
                )):
                    should_reply = True

            if not should_reply:
                return

            # In idle mode (owner has not given any directive yet) Jesus must NOT
            # chat freely. It only asks the owner what to do.
            if mode == "idle":
                await _say(client, uid, event.chat_id, "می‌خوای چیکار کنم برات؟", reply_to=event.message.id)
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
