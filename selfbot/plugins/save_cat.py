"""Save Cat plugin: Automatically clicks the rescue button on Meowie bot messages."""
import asyncio
import html
import re
import time
from telethon import events
from selfbot.config import config

# Per-user status so multi-account managers don't collide.
# Keys: user_id (int)
_SAVE_CAT_STATUS = {}          # uid -> {"active": bool, "scanning": bool, "announce": bool}
_GLOBAL_SCAN_TASKS = {}        # uid -> asyncio.Task
_RESTORE_STARTED = set()       # uid guards against duplicate _restore
_CLICKED = set()
_INFLIGHT = set()

# ── Hot-path caches (avoid awaits on every incoming message) ──
_SELF_INFO = {}   # id(client) -> (uid, first_name, username, ts)
_PEER_CACHE = {}  # (id(client), chat_id) -> InputPeer
_BOT_IDS = set()  # sender ids already confirmed to be bots


async def _self_info(client):
    key = id(client)
    now = time.monotonic()
    cached = _SELF_INFO.get(key)
    if cached and now - cached[3] < 300:
        return cached
    me = await client.get_me()
    info = (
        int(me.id),
        getattr(me, "first_name", None) or "",
        getattr(me, "username", None) or "",
        now,
    )
    _SELF_INFO[key] = info
    return info


def _cached_uid(client):
    cached = _SELF_INFO.get(id(client))
    return cached[0] if cached else None


def _is_owner_named(text, uid, first_name="", username=""):
    """True only when the confirmation text actually names OUR account."""
    norm = _normalize_rescue_text(text)
    if not norm:
        return False
    if uid is not None and str(uid) in norm:
        return True
    if username:
        u = _normalize_rescue_text(username)
        if len(u) >= 3 and u in norm:
            return True
    if first_name:
        fn = _normalize_rescue_text(first_name)
        for token in fn.split():
            if len(token) >= 3 and token in norm:
                return True
    return False

# Backwards-compat shim: some admin panels read SAVE_CAT_STATUS["active"].
# Keep a singleton view reflecting the FIRST-known account; new code uses
# the per-user helpers below.
SAVE_CAT_STATUS = {"active": False, "scanning": False, "announce": False}
GLOBAL_SCAN_TASK = None  # legacy alias for the currently-running scan (first uid)


def _stat(uid):
    return _SAVE_CAT_STATUS.setdefault(
        int(uid), {"active": False, "scanning": False, "announce": False}
    )


def _sync_legacy(uid):
    """Keep the legacy dict in sync for old panel readers."""
    try:
        s = _stat(uid)
        SAVE_CAT_STATUS["active"] = bool(s["active"])
        SAVE_CAT_STATUS["scanning"] = bool(s["scanning"])
        SAVE_CAT_STATUS["announce"] = bool(s["announce"])
    except Exception:
        pass
# Persian "نجات" and English "Rescue", plus a couple of common variants.
# "نجات" alone already matches "نجات پیشی", "نجاتش", "نجات بده", etc.
_RESCUE_KEYWORDS = (
    "نجات",
    "Rescue",
    "نجاتش",
    "ناجی",
)
_PENDING_RESCUES = {}
_RESCUE_CONFIRM_TIMEOUT = 90

_RESCUE_SUCCESS_PHRASES = (
    "نجات شد", "نجات یافت", "نجات پیدا کرد", "نجات داده شد",
    "نجات دادید", "نجات دادی", "نجات کردی", "نجات کردید",
    "نجاتش دادی", "نجاتش دادید", "successfully rescued",
    "rescued successfully", "rescue successful", "you rescued",
    "was rescued", "has been rescued",
)
_RESCUE_FAILURE_PHRASES = (
    "نجات نشد", "نجات ناموفق", "موفق نشدی", "نتوانستی",
    "failed to rescue", "rescue failed", "could not rescue",
    "escaped", "فرار کرد",
)


def _normalize_rescue_text(text):
    value = str(text or "").casefold().replace("ي", "ی").replace("ك", "ک")
    for char in ("\u200c", "\u200d", "\u200e", "\u200f", "\ufeff", "ـ"):
        value = value.replace(char, " ")
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    return re.sub(r"\s+", " ", value).strip()


def _is_rescue_success(text):
    normalized = _normalize_rescue_text(text)
    if not normalized or any(marker in normalized for marker in _RESCUE_FAILURE_PHRASES):
        return False
    return any(phrase in normalized for phrase in _RESCUE_SUCCESS_PHRASES)


def _prune_pending_rescues():
    now = time.monotonic()
    for key, item in list(_PENDING_RESCUES.items()):
        if now - item["clicked_at"] > _RESCUE_CONFIRM_TIMEOUT:
            _PENDING_RESCUES.pop(key, None)
    while len(_PENDING_RESCUES) > 300:
        oldest = min(_PENDING_RESCUES, key=lambda key: _PENDING_RESCUES[key]["clicked_at"])
        _PENDING_RESCUES.pop(oldest, None)


async def _announce_rescue_success(client, chat_id, uid=None, msg_id=None):
    if uid is not None and not _stat(uid).get("announce"):
        return False
    if uid is None and not SAVE_CAT_STATUS.get("announce"):
        return False
    try:
        entity = await client.get_entity(chat_id)
        title = getattr(entity, "title", None) or getattr(entity, "username", None) or str(chat_id)
        link = ""
        try:
            s = str(int(chat_id))
            if s.startswith("-100") and msg_id:
                link = f"https://t.me/c/{s[4:]}/{int(msg_id)}"
        except Exception:
            link = ""
        try:
            from datetime import datetime as _dt
            _when = _dt.now().strftime("%Y-%m-%d %H:%M")
        except Exception:
            _when = ""
        body = (
            "🐈 <b>یه پیشی با موفقیت نجات پیدا کرد!</b> ✨\n\n"
            f"📍 <b>گروه:</b> {html.escape(str(title))}\n"
            f"🕒 <b>زمان:</b> {_when}\n"
            + (f"🔗 <a href=\"{link}\">مشاهده پیام</a>\n" if link else "")
            + "\n🛡 Jesus Self"
        )
        # Always announce in Saved Messages ("me") — never in the panel chat or group.
        try:
            await client.send_message("me", body, parse_mode="html", link_preview=False)
        except Exception:
            try:
                me = await client.get_me()
                await client.send_message(me.id, body, parse_mode="html", link_preview=False)
            except Exception:
                pass
        print(f"[SAVE CAT] confirmed rescue announced for chat={chat_id}")
        return True
    except Exception as exc:
        print(f"[SAVE CAT] success announcement failed: {type(exc).__name__}: {exc}")
        return False


async def _confirm_rescue_success(client, event, uid=None):
    # Cheapest sync check first: most incoming messages are not confirmations.
    if not _is_rescue_success(event.raw_text or ""):
        return False
    if uid is None:
        try:
            m = await client.get_me()
            uid = m.id
        except Exception:
            uid = None
    if uid is None or not _stat(uid).get("announce"):
        return False
    try:
        sender = await event.get_sender()
        chat_id = int(event.chat_id)
    except Exception as exc:
        print(f"[SAVE CAT] cannot verify rescue confirmation: {type(exc).__name__}: {exc}")
        return False
    if not getattr(sender, "bot", False):
        return False

    _prune_pending_rescues()
    bot_id = getattr(sender, "id", None)
    candidates = [
        key for key, item in _PENDING_RESCUES.items()
        if key[0] == chat_id and item["bot_id"] == bot_id
    ]
    reply = getattr(event.message, "reply_to", None)
    reply_id = getattr(reply, "reply_to_msg_id", None)
    message_id = getattr(event.message, "id", None)
    exact = [key for key in candidates if key[1] == message_id or (reply_id and key[1] == reply_id)]

    if len(exact) == 1:
        matched = exact[0]
    elif not exact and len(candidates) == 1:
        matched = candidates[0]
    else:
        if candidates:
            print(f"[SAVE CAT] ambiguous success confirmation; refusing announcement in chat={chat_id}")
        return False

    _PENDING_RESCUES.pop(matched, None)
    # Only announce when the confirmation text names OUR account (not a rival).
    try:
        info = await _self_info(client)
        first_name, username = info[1], info[2]
    except Exception:
        first_name, username = "", ""
    if not _is_owner_named(event.raw_text or "", uid, first_name, username):
        print(f"[SAVE CAT] confirmation does not name owner uid={uid}; skipping announcement")
        return False
    print(f"[SAVE CAT] verified successful rescue in chat={chat_id}, source_message={matched[1]}")
    await _announce_rescue_success(client, chat_id, uid=uid, msg_id=matched[1])
    return True


def _is_rescue_button(button):
    """Only accept an explicitly labelled rescue action; never guess a button."""
    text = (getattr(button, "text", "") or "").strip()
    normalized = _normalize_rescue_text(text)
    return any(keyword.casefold() in normalized for keyword in _RESCUE_KEYWORDS)


def _pick_rescue_button(buttons, body=""):
    """Choose the correct rescue button with priority for «نجات پیشی خیابونی»."""
    def _norm(b):
        return _normalize_rescue_text(getattr(b, "text", "") or "")

    body_low = _normalize_rescue_text(body or "")

    # 1) Exact / near-exact «نجات پیشی خیابونی» (with or without emoji).
    for b in buttons:
        n = _norm(b)
        if ("خیابانی" in n or "خیابونی" in n) and "نجات" in n:
            return b
    # 2) Any button that has both «نجات» and «پیشی».
    for b in buttons:
        n = _norm(b)
        if "نجات" in n and "پیشی" in n:
            return b
    # 3) Any rescue-labelled button (existing behaviour).
    for b in buttons:
        if _is_rescue_button(b):
            return b
    # 4) Body explicitly asks for rescue and there are buttons → first button.
    if body_low and "نجات" in body_low and buttons:
        return buttons[0]
    # 5) Last resort: body mentions a cat and there are buttons → first button.
    if body_low and any(w in body_low for w in ("گربه", "پیشی", "خیابونی", "خیابانی", "cat", "kitten")) and buttons:
        return buttons[0]
    return None


def _has_rescue(msg):
    markup = getattr(msg, "reply_markup", None)
    if not markup:
        return False
    return any(_is_rescue_button(button) for row in markup.rows for button in row.buttons)


async def _try_rescue(client, chat_id, msg, uid=None):
    """Submit one explicit rescue callback and wait for confirmed success."""
    key = (chat_id, msg.id)
    if key in _INFLIGHT or key in _CLICKED:
        return
    _INFLIGHT.add(key)
    pending_added = False
    try:
        markup = getattr(msg, "reply_markup", None)
        if not markup:
            try:
                current = await client.get_messages(chat_id, ids=msg.id)
                if current:
                    msg = current
                    markup = getattr(msg, "reply_markup", None)
            except Exception as exc:
                print(f"[SAVE CAT] message refresh failed: {type(exc).__name__}: {exc}")
        if not markup:
            return

        buttons = [button for row in markup.rows for button in row.buttons]
        labels = [getattr(b, "text", "") for b in buttons]
        print(f"[SAVE CAT] buttons available: {labels}")
        body_low = _normalize_rescue_text(getattr(msg, "raw_text", "") or "")
        target = _pick_rescue_button(buttons, body=body_low)
        if target is None:
            print("[SAVE CAT] no rescue button found; refusing to click")
            return

        bot_id = getattr(msg, "sender_id", None)
        _announce_on = bool(uid is not None and _stat(uid).get("announce"))
        if _announce_on and bot_id is not None:
            _PENDING_RESCUES[key] = {"bot_id": bot_id, "clicked_at": time.monotonic()}
            _prune_pending_rescues()
            pending_added = True

        try:
            callback_data = getattr(target, "data", None)
            peer = None
            if callback_data is not None:
                from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
                _pkey = (id(client), int(chat_id))
                peer = _PEER_CACHE.get(_pkey)
                if peer is None:
                    peer = await client.get_input_entity(chat_id)
                    _PEER_CACHE[_pkey] = peer
            answer = None
            _ok = False
            for _attempt in range(3):
                try:
                    if callback_data is not None:
                        answer = await client(GetBotCallbackAnswerRequest(peer=peer, msg_id=msg.id, data=callback_data))
                    else:
                        answer = await target.click()
                    _ok = True
                    break
                except Exception as _ce:
                    print(f"[SAVE CAT] rescue click attempt {_attempt + 1}/3 failed: {type(_ce).__name__}: {_ce}")
                    await asyncio.sleep(0.05)
            if not _ok:
                raise RuntimeError("rescue click failed after 3 attempts")
            _CLICKED.add(key)
            if len(_CLICKED) > 2000:
                _CLICKED.clear()
            print(f"[SAVE CAT] rescue click submitted (up to 3 tries); awaiting success confirmation in chat={chat_id}, message={msg.id}")

            callback_text = getattr(answer, "message", None) if answer is not None else None
            if pending_added and callback_text and _is_rescue_success(callback_text):
                if _PENDING_RESCUES.pop(key, None) is not None:
                    await _announce_rescue_success(client, chat_id, uid=uid, msg_id=key[1])
        except Exception as exc:
            if pending_added:
                _PENDING_RESCUES.pop(key, None)
            print(f"[SAVE CAT] rescue click failed: {type(exc).__name__}: {exc}")
    finally:
        _INFLIGHT.discard(key)


async def global_scan_loop(client, uid):
    while _stat(uid).get("scanning"):
        try:
            async for dialog in client.iter_dialogs():
                if not _stat(uid).get("scanning"):
                    break
                if dialog.is_group:
                    try:
                        messages = await client.get_messages(dialog.id, limit=15)
                        for msg in messages or []:
                            if _has_rescue(msg):
                                await _try_rescue(client, dialog.id, msg, uid=uid)
                    except Exception:
                        pass
            await asyncio.sleep(2)
        except Exception as e:
            print(f"[SAVE CAT GLOBAL] Error: {e}")
            txt = str(e).lower()
            await asyncio.sleep(60 if "flood" in txt else 5)

def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}نجات[\s\u200c]*پیشی[\s\u200c]*(روشن|خاموش)[\s\u200c]*$"))  # noqa: F811
    async def toggle_save_cat(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import set_save_cat_active
        s = _stat(me.id)
        state = event.pattern_match.group(1)
        if state == "روشن":
            s["active"] = True
            await set_save_cat_active(me.id, 1)
            _sync_legacy(me.id)
            await event.edit("✅ **نجات پیشی روشن شد.** از این به بعد گربه‌ها رو نجات می‌دم!")
        else:
            s["active"] = False
            await set_save_cat_active(me.id, 0)
            _sync_legacy(me.id)
            await event.edit("❌ **نجات پیشی خاموش شد.**")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:اعلان|اعلام)[\s\u200c]+نجات(?:[\s\u200c]+پیشی)?[\s\u200c]*(روشن|خاموش)[\s\u200c]*$"))
    async def toggle_announce(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import set_save_cat_announce
        state = event.pattern_match.group(1)
        on = 1 if state == "روشن" else 0
        await set_save_cat_announce(me.id, on)
        _stat(me.id)["announce"] = bool(on)
        _sync_legacy(me.id)
        if on:
            await event.edit("✅ **اعلام نجات روشن شد.** هر پیشی که نجات بدم توی Saved Messages اعلام می‌شه.")
        else:
            await event.edit("❌ **اعلام نجات خاموش شد.**")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}نجات[\s\u200c]+در[\s\u200c]+تمامی[\s\u200c]+چت[\s\u200c]*ها[\s\u200c]*$"))
    async def scan_all_chats(event: events.NewMessage.Event) -> None:
        global GLOBAL_SCAN_TASK
        me = await client.get_me()
        from bot.database import set_save_cat_scanning, set_save_cat_active
        s = _stat(me.id)
        s["scanning"] = True
        s["active"] = True
        await set_save_cat_scanning(me.id, 1)
        await set_save_cat_active(me.id, 1)
        _sync_legacy(me.id)
        await event.edit("⌛ **اسکنر سراسری روشن شد.** از این به بعد به صورت دائمی تمام گروه‌ها رو چک می‌کنم.")
        old = _GLOBAL_SCAN_TASKS.pop(int(me.id), None)
        if old and not old.done():
            try:
                old.cancel()
            except Exception:
                pass
        task = asyncio.create_task(global_scan_loop(client, me.id))
        _GLOBAL_SCAN_TASKS[int(me.id)] = task
        GLOBAL_SCAN_TASK = task  # legacy alias

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}توقف[\s\u200c]+نجات[\s\u200c]+سراسری[\s\u200c]*$"))
    async def stop_global_scan(event: events.NewMessage.Event) -> None:
        global GLOBAL_SCAN_TASK
        try:
            me = await client.get_me()
            from bot.database import set_save_cat_scanning
            _stat(me.id)["scanning"] = False
            _sync_legacy(me.id)
            await set_save_cat_scanning(me.id, 0)
            task = _GLOBAL_SCAN_TASKS.pop(int(me.id), None)
            if task and not task.done():
                try:
                    task.cancel()
                except Exception:
                    pass
            GLOBAL_SCAN_TASK = None
        except Exception:
            pass
        await event.edit("OK stopped global scan")

    async def _restore():
        for _ in range(90):
            try:
                if client.is_connected():
                    break
            except Exception:
                pass
            await asyncio.sleep(1)
        try:
            me = await client.get_me()
            uid = int(me.id)
            if uid in _RESTORE_STARTED:
                return
            _RESTORE_STARTED.add(uid)
            from bot.database import (
                get_save_cat_active, get_save_cat_announce,
                get_save_cat_scanning, set_save_cat_scanning,
            )
            s = _stat(uid)
            s["active"] = await get_save_cat_active(uid)
            s["announce"] = await get_save_cat_announce(uid)
            # Try to resume a persisted global scan; fallback gracefully.
            try:
                _was_scanning = await get_save_cat_scanning(uid)
            except Exception:
                _was_scanning = 0
            if _was_scanning:
                s["scanning"] = True
                old = _GLOBAL_SCAN_TASKS.pop(uid, None)
                if old and not old.done():
                    try:
                        old.cancel()
                    except Exception:
                        pass
                _GLOBAL_SCAN_TASKS[uid] = asyncio.create_task(global_scan_loop(client, uid))
                print(f"[SAVE CAT] resumed global scan for uid={uid}")
            else:
                s["scanning"] = False
                try:
                    await set_save_cat_scanning(uid, 0)
                except Exception:
                    pass
            _sync_legacy(uid)
            print(f"[SAVE CAT] restore done for uid={uid} (active={s['active']}, announce={s['announce']}, scanning={s['scanning']})")
        except Exception as exc:
            print(f"[SAVE CAT] restore error: {exc}")
    asyncio.create_task(_restore())

    async def _handle_cat_message(event):
        try:
            # ── HOT PATH: cheapest checks first, no awaits until needed ──
            _uid = _cached_uid(client)
            if _uid is None:
                try:
                    me = await client.get_me()
                    _uid = int(me.id)
                    _SELF_INFO[id(client)] = (
                        _uid,
                        getattr(me, "first_name", None) or "",
                        getattr(me, "username", None) or "",
                        time.monotonic(),
                    )
                except Exception:
                    _uid = None
            if _uid is None:
                return
            if await _confirm_rescue_success(client, event, uid=_uid):
                return
            s = _stat(_uid)
            if not (s.get("active") or s.get("scanning")):
                return
            msg = event.message
            if msg is None:
                return
            # No keyboard → can never be a rescue prompt. But the bot may attach
            # the keyboard via a follow-up edit; if the body already looks like a
            # rescue prompt, do a quick refetch before giving up.
            _mk = getattr(msg, "reply_markup", None)
            if _mk is None:
                _body_check = _normalize_rescue_text(getattr(msg, "raw_text", "") or "")
                if any(w in _body_check for w in ("گربه", "پیشی", "خیابونی", "خیابانی", "نجات")):
                    await asyncio.sleep(0.15)
                    try:
                        refreshed = await client.get_messages(event.chat_id, ids=msg.id)
                        if refreshed:
                            msg = refreshed
                            _mk = getattr(msg, "reply_markup", None)
                    except Exception:
                        pass
                if _mk is None:
                    return

            # Never treat the management bot's own panel as a rescue prompt.
            try:
                if int(event.chat_id) == int(_uid):
                    return  # Saved Messages
            except Exception:
                pass

            # Skip any keyboard that belongs to the management panel (sync).
            try:
                from telethon.tl.types import ReplyInlineMarkup as _RIM
                if isinstance(_mk, _RIM):
                    for _row in _mk.rows:
                        for _b in _row.buttons:
                            _d = getattr(_b, "data", None)
                            if _d:
                                _ds = _d.decode("utf-8", "ignore")
                                if _ds.startswith(("cat_", "tool_", "feat_", "pers_", "manage_", "sec_", "curse_", "enemy_", "toggle_", "tog_", "refresh_", "back_", "panel", "otp_")):
                                    return
            except Exception:
                pass

            # Decide if this is a rescue prompt.
            has_rescue = _has_rescue(msg)
            if not has_rescue:
                body_low = _normalize_rescue_text(getattr(msg, "raw_text", "") or "")
                if any(w in body_low for w in ("نجات", "گربه", "پیشی", "خیابونی", "خیابانی", "cat", "kitten")):
                    has_rescue = True
                    print(f"[SAVE CAT] relaxed rescue detection for msg_id={msg.id} body={body_low[:60]!r}")
            if not has_rescue:
                return

            # One get_sender call, reused for bot + username checks.
            try:
                sender = await event.get_sender()
            except Exception as se:
                print(f"[SAVE CAT] get_sender failed: {type(se).__name__}: {se}")
                sender = None
            try:
                import os as _os
                _mgmt_bots = {
                    (_os.getenv("PANEL_BOT_USERNAME") or "").lstrip("@").lower(),
                    (_os.getenv("PREMIUM_BOT_USERNAME") or "").lstrip("@").lower(),
                } - {""}
            except Exception:
                _mgmt_bots = set()
            _uname = (getattr(sender, "username", None) or "").lower() if sender else ""
            if _uname and _uname in _mgmt_bots:
                return
            if sender is not None and not getattr(sender, "bot", False):
                body = (getattr(msg, "raw_text", "") or "").casefold()
                if not any(w in body for w in ("نجات", "گربه", "پیشی", "cat", "kitten")):
                    print(f"[SAVE CAT] non-bot sender without cat keywords; skipping msg_id={msg.id}")
                    return

            print(f"[SAVE CAT] proceeding to rescue: chat={event.chat_id} msg_id={msg.id}")
            await _try_rescue(client, event.chat_id, msg, uid=_uid)
        except Exception as exc:
            print(f"[SAVE CAT] handler error: {type(exc).__name__}: {exc}")

    @client.on(events.NewMessage(incoming=True))
    async def on_cat_message(event: events.NewMessage.Event) -> None:
        await _handle_cat_message(event)

    @client.on(events.MessageEdited(incoming=True))
    async def on_edited_cat_message(event: events.MessageEdited.Event) -> None:
        await _handle_cat_message(event)
