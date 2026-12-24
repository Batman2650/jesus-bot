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

# ── Rescue cadence (Meowie posts a rescue prompt every ~25 min per group) ──
_WATCH_INTERVAL = 1500.0     # 25 minutes between rescue prompts in one chat
_WATCH_LEAD = 60.0           # start watching 1 minute early (hard window)
_WATCH_TASKS = {}            # uid -> asyncio.Task
_WATCH_CHAT_CACHE = {}       # id(client) -> (uid, [(chat_id, ts), ...], cache_ts)
_SEEN_RESCUE_TS = {}         # (uid, chat_id) -> last rescue message ts
_WATCH_WINDOW = 75.0         # how long the tight window stays armed after the 25-min mark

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
    """True ONLY for the «نجات پیشی خیابونی» (street-cat rescue) button.

    Any other button is ignored — no guessing, no fallbacks. This keeps the
    hot path a single cheap substring check.
    """
    text = (getattr(button, "text", "") or "").strip()
    if not text:
        return False
    normalized = _normalize_rescue_text(text)
    return "نجات" in normalized and (
        "خیابونی" in normalized or "خیابانی" in normalized
    )


def _pick_rescue_button(buttons, body=""):
    """Return ONLY the «نجات پیشی خیابونی» button, or None."""
    for b in buttons:
        if _is_rescue_button(b):
            return b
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
            _last_exc = None
            if callback_data is None:
                # KeyboardInlineButton has no .click() method; without callback_data
                # there is nothing we can invoke. Skip instead of retrying 5x and
                # spamming AttributeError in the log.
                print(f"[SAVE CAT] rescue button has no callback_data; skipping (chat={chat_id}, msg={msg.id})")
                return
            for _attempt in range(5):
                try:
                    answer = await client(GetBotCallbackAnswerRequest(peer=peer, msg_id=msg.id, data=callback_data))
                    _ok = True
                    break
                except Exception as _ce:
                    _last_exc = _ce
                    _name = type(_ce).__name__
                    print(f"[SAVE CAT] rescue click attempt {_attempt + 1}/5 failed: {_name}: {_ce}")
                    # FloodWait: respect the server-requested delay, then retry
                    _wait = getattr(_ce, "seconds", None)
                    if _wait:
                        try:
                            _wait = min(float(_wait), 30.0)
                        except Exception:
                            _wait = 5.0
                        await asyncio.sleep(_wait + 0.5)
                    else:
                        await asyncio.sleep(0.05)
            if not _ok:
                raise RuntimeError(f"rescue click failed after 5 attempts: {_last_exc!r}")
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


def _is_group_chat(dialog):
    try:
        return bool(dialog.is_group)
    except Exception:
        return False


async def _collect_group_chat_ids(client):
    """Return all group chat ids this account can see (one full pass)."""
    out = []
    try:
        async for dialog in client.iter_dialogs():
            if _is_group_chat(dialog):
                out.append(int(dialog.id))
    except Exception as exc:
        print(f"[SAVE CAT WATCH] dialog scan failed: {type(exc).__name__}: {exc}")
    return out


async def watch_loop(client, uid):
    # Watcher disabled — see _ensure_watch_task. Event-driven handling is enough
    # and does not trigger FloodWait.
    return
    """Per-chat 25-minute rescue watcher.

    Meowie emits a «نجات پیشی خیابونی» prompt roughly every 25 min in each
    group. We persist only `next_ts` per (user, chat) — tiny rows — and start
    tight 1-minute-window scanning one minute before that mark so the click
    lands on time in every chat.
    """
    try:
        from bot.database import (
            seed_save_cat_watch, get_due_save_cat_watch,
            set_save_cat_watch_next, touch_save_cat_watch,
        )
    except Exception:
        return
    # Seed the watch table once from the current dialog list.
    try:
        chats = await _collect_group_chat_ids(client)
        if chats:
            now_ts = time.time()
            # Stagger the first scan so all chats don't fire at the same second.
            await seed_save_cat_watch(uid, chats, now_ts + _WATCH_LEAD)
            print(f"[SAVE CAT WATCH] seeded {len(chats)} chats for uid={uid}")
    except Exception as exc:
        print(f"[SAVE CAT WATCH] seed failed: {type(exc).__name__}: {exc}")

    while _stat(uid).get("scanning") or _stat(uid).get("active"):
        try:
            now_ts = time.time()
            due = await get_due_save_cat_watch(uid, now_ts, lead=_WATCH_LEAD, limit=8)
            if not due:
                # Re-seed new chats (joined after the watcher started) occasionally.
                try:
                    chats = await _collect_group_chat_ids(client)
                    if chats:
                        await seed_save_cat_watch(uid, chats, now_ts + _WATCH_INTERVAL)
                except Exception:
                    pass
                await asyncio.sleep(5)
                continue

            for row in due:
                chat_id = int(row["chat_id"])
                target_ts = float(row["next_ts"])
                # Tight window: poll the last messages of THIS chat every 0.4s
                # from 1 minute before the mark until the prompt appears or the
                # window expires. This is the «خیلی سخت‌گیرانه» part.
                deadline = target_ts + _WATCH_WINDOW
                found = False
                while time.time() < deadline:
                    if not (_stat(uid).get("scanning") or _stat(uid).get("active")):
                        return
                    try:
                        msgs = await client.get_messages(chat_id, limit=8)
                    except Exception:
                        msgs = None
                    for m in msgs or []:
                        try:
                            if _has_rescue(m):
                                await _try_rescue(client, chat_id, m, uid=uid)
                                found = True
                                break
                        except Exception:
                            pass
                    if found:
                        break
                    await asyncio.sleep(0.4)

                if found:
                    # Next prompt ~25 min after this one.
                    await set_save_cat_watch_next(uid, chat_id, time.time() + _WATCH_INTERVAL)
                else:
                    # No prompt seen in the window → check again in 2 minutes,
                    # not the full 25, so a shifted schedule is never missed.
                    await set_save_cat_watch_next(uid, chat_id, time.time() + 120.0)
                await asyncio.sleep(0.1)

            await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[SAVE CAT WATCH] loop error: {type(exc).__name__}: {exc}")
            await asyncio.sleep(5)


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
            _ensure_watch_task(client, int(me.id))
            await event.edit("✅ **نجات پیشی روشن شد.** از این به بعد گربه‌ها رو نجات می‌دم!")
        else:
            s["active"] = False
            await set_save_cat_active(me.id, 0)
            _sync_legacy(me.id)
            t = _WATCH_TASKS.pop(int(me.id), None)
            if t and not t.done():
                try:
                    t.cancel()
                except Exception:
                    pass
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
        _ensure_watch_task(client, int(me.id))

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
            wt = _WATCH_TASKS.pop(int(me.id), None)
            if wt and not wt.done():
                try:
                    wt.cancel()
                except Exception:
                    pass
        except Exception:
            pass
        await event.edit("OK stopped global scan")

    def _ensure_watch_task(client, uid):
        # DISABLED on purpose.
        # The aggressive per-chat polling watcher caused Telegram FloodWait
        # storms (hundreds of get_messages calls per minute), which blocked
        # the client and broke BOTH rescue clicks and the fridge.
        # Rescue prompts are caught instantly by the incoming-message handler,
        # which is event-driven and costs nothing when nothing is happening.
        return None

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
            if s.get("active") or s.get("scanning"):
                _ensure_watch_task(client, uid)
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
            # Only the exact «نجات پیشی خیابونی» button matters. No keyboard →
            # not a rescue prompt (bail before any await for maximum speed).
            _mk = getattr(msg, "reply_markup", None)
            if _mk is None:
                return
            # Fast reject: the keyboard must contain a نجات+خیابونی button.
            if not _has_rescue(msg):
                return

            # Never treat Saved Messages as a rescue prompt.
            try:
                if int(event.chat_id) == int(_uid):
                    return
            except Exception:
                pass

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
            # No DB write here: every extra await before the click costs speed.
            await _try_rescue(client, event.chat_id, msg, uid=_uid)
        except Exception as exc:
            print(f"[SAVE CAT] handler error: {type(exc).__name__}: {exc}")

    @client.on(events.NewMessage(incoming=True))
    async def on_cat_message(event: events.NewMessage.Event) -> None:
        await _handle_cat_message(event)

    @client.on(events.MessageEdited(incoming=True))
    async def on_edited_cat_message(event: events.MessageEdited.Event) -> None:
        await _handle_cat_message(event)
