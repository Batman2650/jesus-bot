"""Save Cat plugin: Automatically clicks the rescue button on Meowie bot messages."""
import asyncio
import html
import re
import time
from telethon import events
from selfbot.config import config

SAVE_CAT_STATUS = {"active": False, "scanning": False, "announce": False}
GLOBAL_SCAN_TASK = None
_CLICKED = set()
_INFLIGHT = set()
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


async def _announce_rescue_success(client, chat_id):
    if not SAVE_CAT_STATUS.get("announce"):
        return False
    try:
        entity = await client.get_entity(chat_id)
        title = getattr(entity, "title", None) or getattr(entity, "username", None) or str(chat_id)
        body = (
            "🐈 <b>یه پیشی با موفقیت نجات پیدا کرد!</b> ✨\n\n"
            f"📍 <b>گروه:</b> {html.escape(str(title))}\n\n"
            "🛡 Jesus Self"
        )
        from bot.notify import notify
        me = await client.get_me()
        await notify(client, body, user_id=me.id, parse_mode="html")
        print(f"[SAVE CAT] confirmed rescue announced for chat={chat_id}")
        return True
    except Exception as exc:
        print(f"[SAVE CAT] success announcement failed: {type(exc).__name__}: {exc}")
        return False


async def _confirm_rescue_success(client, event):
    if not SAVE_CAT_STATUS.get("announce") or not _is_rescue_success(event.raw_text or ""):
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
    print(f"[SAVE CAT] verified successful rescue in chat={chat_id}, source_message={matched[1]}")
    await _announce_rescue_success(client, chat_id)
    return True


def _is_rescue_button(button):
    """Only accept an explicitly labelled rescue action; never guess a button."""
    text = (getattr(button, "text", "") or "").strip()
    normalized = text.replace("ي", "ی").replace("ك", "ک").casefold()
    return any(keyword.casefold() in normalized for keyword in _RESCUE_KEYWORDS)


def _has_rescue(msg):
    markup = getattr(msg, "reply_markup", None)
    if not markup:
        return False
    return any(_is_rescue_button(button) for row in markup.rows for button in row.buttons)


async def _try_rescue(client, chat_id, msg):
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
        target = next((button for button in buttons if _is_rescue_button(button)), None)
        if target is None:
            # Single-button fallback (same heuristic as _handle_cat_message)
            if len(buttons) == 1:
                body = (getattr(msg, "raw_text", "") or "").casefold()
                if any(w in body for w in ("نجات", "گربه", "پیشی", "cat", "kitten")):
                    target = buttons[0]
                    print(f"[SAVE CAT] single-button fallback inside _try_rescue: {labels[0]!r}")
                else:
                    print("[SAVE CAT] no rescue label and single-button without cat keywords; skipping")
                    return
            else:
                print("[SAVE CAT] no explicitly labelled rescue button; refusing to click")
                return

        bot_id = getattr(msg, "sender_id", None)
        if SAVE_CAT_STATUS.get("announce") and bot_id is not None:
            _PENDING_RESCUES[key] = {"bot_id": bot_id, "clicked_at": time.monotonic()}
            _prune_pending_rescues()
            pending_added = True

        try:
            callback_data = getattr(target, "data", None)
            if callback_data is not None:
                from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
                peer = await client.get_input_entity(chat_id)
                answer = await client(GetBotCallbackAnswerRequest(peer=peer, msg_id=msg.id, data=callback_data))
            else:
                answer = await target.click()
            _CLICKED.add(key)
            if len(_CLICKED) > 2000:
                _CLICKED.clear()
            print(f"[SAVE CAT] rescue click submitted; awaiting success confirmation in chat={chat_id}, message={msg.id}")

            callback_text = getattr(answer, "message", None) if answer is not None else None
            if pending_added and callback_text and _is_rescue_success(callback_text):
                if _PENDING_RESCUES.pop(key, None) is not None:
                    await _announce_rescue_success(client, chat_id)
        except Exception as exc:
            if pending_added:
                _PENDING_RESCUES.pop(key, None)
            print(f"[SAVE CAT] rescue click failed: {type(exc).__name__}: {exc}")
    finally:
        _INFLIGHT.discard(key)


async def global_scan_loop(client):
    while SAVE_CAT_STATUS["scanning"]:
        try:
            async for dialog in client.iter_dialogs():
                if not SAVE_CAT_STATUS["scanning"]:
                    break
                if dialog.is_group:
                    try:
                        messages = await client.get_messages(dialog.id, limit=15)
                        for msg in messages or []:
                            if _has_rescue(msg):
                                await _try_rescue(client, dialog.id, msg)
                    except Exception:
                        pass
            await asyncio.sleep(20)
        except Exception as e:
            print(f"[SAVE CAT GLOBAL] Error: {e}")
            txt = str(e).lower()
            await asyncio.sleep(60 if "flood" in txt else 5)

def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}نجات پیشی\s*(روشن|خاموش)$"))
    async def toggle_save_cat(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import set_save_cat_active
        state = event.pattern_match.group(1)
        if state == "روشن":
            SAVE_CAT_STATUS["active"] = True
            await set_save_cat_active(me.id, 1)
            await event.edit("✅ **نجات پیشی روشن شد.** از این به بعد گربه‌ها رو نجات می‌دم!")
        else:
            SAVE_CAT_STATUS["active"] = False
            await set_save_cat_active(me.id, 0)
            await event.edit("❌ **نجات پیشی خاموش شد.**")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:اعلان|اعلام) نجات پیشی\s*(روشن|خاموش)$"))
    async def toggle_announce(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import set_save_cat_announce
        state = event.pattern_match.group(1)
        on = 1 if state == "روشن" else 0
        await set_save_cat_announce(me.id, on)
        SAVE_CAT_STATUS["announce"] = bool(on)
        if on:
            await event.edit("✅ **اعلام نجات روشن شد.** هر پیشی که نجات بدم توی Saved Messages اعلام می‌شه.")
        else:
            await event.edit("❌ **اعلام نجات خاموش شد.**")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}نجات در تمامی چت ها$"))
    async def scan_all_chats(event: events.NewMessage.Event) -> None:
        global GLOBAL_SCAN_TASK
        me = await client.get_me()
        from bot.database import set_save_cat_scanning, set_save_cat_active
        SAVE_CAT_STATUS["scanning"] = True
        SAVE_CAT_STATUS["active"] = True
        await set_save_cat_scanning(me.id, 1)
        await set_save_cat_active(me.id, 1)
        await event.edit("⌛ **اسکنر سراسری روشن شد.** از این به بعد به صورت دائمی تمام گروه‌ها رو چک می‌کنم.")
        if GLOBAL_SCAN_TASK and not GLOBAL_SCAN_TASK.done():
            GLOBAL_SCAN_TASK.cancel()
        GLOBAL_SCAN_TASK = asyncio.create_task(global_scan_loop(client))

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}توقف نجات سراسری$"))
    async def stop_global_scan(event: events.NewMessage.Event) -> None:
        global GLOBAL_SCAN_TASK
        SAVE_CAT_STATUS["scanning"] = False
        try:
            me = await client.get_me()
            from bot.database import set_save_cat_scanning
            await set_save_cat_scanning(me.id, 0)
        except Exception:
            pass
        if GLOBAL_SCAN_TASK and not GLOBAL_SCAN_TASK.done():
            GLOBAL_SCAN_TASK.cancel()
        await event.edit("OK stopped global scan")

    async def _restore():
        try:
            me = await client.get_me()
            from bot.database import get_save_cat_active, get_save_cat_announce, set_save_cat_scanning
            SAVE_CAT_STATUS["active"] = await get_save_cat_active(me.id)
            SAVE_CAT_STATUS["announce"] = await get_save_cat_announce(me.id)
            # Do not silently restart a persisted all-chat scanner after a process restart.
            SAVE_CAT_STATUS["scanning"] = False
            await set_save_cat_scanning(me.id, 0)
            print("[SAVE CAT] automatic global scan restore disabled; explicit command required")
        except Exception as exc:
            print(f"[SAVE CAT] restore error: {exc}")
    asyncio.create_task(_restore())

    async def _handle_cat_message(event):
        try:
            if await _confirm_rescue_success(client, event):
                return
            if not (SAVE_CAT_STATUS.get("active") or SAVE_CAT_STATUS.get("scanning")):
                return
            msg = event.message
            if msg is None:
                return

            has_rescue = _has_rescue(msg)
            if not has_rescue:
                # Fallback: a SINGLE-button message whose body mentions a cat is
                # very likely a rescue prompt (Meowie may label the button with
                # an emoji or a different word).
                markup = getattr(msg, "reply_markup", None)
                if markup:
                    try:
                        buttons = [b for row in markup.rows for b in row.buttons]
                    except Exception:
                        buttons = []
                    if len(buttons) == 1:
                        body = (getattr(msg, "raw_text", "") or "").casefold()
                        if any(w in body for w in ("نجات", "گربه", "پیشی", "cat", "kitten")):
                            has_rescue = True
                            print(f"[SAVE CAT] single-button fallback for msg_id={msg.id} label={getattr(buttons[0], 'text', '')!r}")
                if not has_rescue:
                    return

            # Sender check: allow known bots AND cases where sender info is
            # unavailable (channel messages, cache miss). Only block a positive
            # non-bot sender if there are no cat keywords in the text.
            try:
                sender = await event.get_sender()
            except Exception as se:
                print(f"[SAVE CAT] get_sender failed: {type(se).__name__}: {se}")
                sender = None
            if sender is not None and not getattr(sender, "bot", False):
                body = (getattr(msg, "raw_text", "") or "").casefold()
                if not any(w in body for w in ("نجات", "گربه", "پیشی", "cat", "kitten")):
                    print(f"[SAVE CAT] non-bot sender without cat keywords; skipping msg_id={msg.id}")
                    return

            print(f"[SAVE CAT] proceeding to rescue: chat={event.chat_id} msg_id={msg.id}")
            await _try_rescue(client, event.chat_id, msg)
        except Exception as exc:
            print(f"[SAVE CAT] handler error: {type(exc).__name__}: {exc}")

    @client.on(events.NewMessage(incoming=True))
    async def on_cat_message(event: events.NewMessage.Event) -> None:
        await _handle_cat_message(event)

    @client.on(events.MessageEdited(incoming=True))
    async def on_edited_cat_message(event: events.MessageEdited.Event) -> None:
        await _handle_cat_message(event)
