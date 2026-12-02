from pathlib import Path

path = Path('selfbot/plugins/save_cat.py')
source = path.read_text(encoding='utf-8')
source = source.replace('import asyncio\n', 'import asyncio\nimport html\nimport re\nimport time\n', 1)
marker = '_INFLIGHT = set()\n'
assert source.count(marker) == 1
helpers = '''
_PENDING_RESCUES = {}
_RESCUE_CONFIRM_TIMEOUT = 90
_RESCUE_SUCCESS_PHRASES = (
    "نجات شد", "نجات یافت", "نجات پیدا کرد", "با موفقیت نجات",
    "پیشی نجات داده شد", "گربه نجات داده شد", "نجات دادی",
    "successfully rescued", "rescued successfully", "rescue successful",
    "you rescued", "cat was rescued", "kitten was rescued",
)
_RESCUE_FAILURE_PHRASES = (
    "نجات نشد", "نجات ناموفق", "نتوانستی", "موفق نشدی",
    "failed to rescue", "rescue failed", "could not rescue", "escaped",
    "فرار کرد",
)


def _normalize_rescue_text(text):
    value = str(text or "").casefold().replace("ي", "ی").replace("ك", "ک")
    for char in ("\\u200c", "\\u200d", "\\u200e", "\\u200f", "\\ufeff", "ـ"):
        value = value.replace(char, " ")
    value = re.sub(r"[\\u064b-\\u065f\\u0670]", "", value)
    return re.sub(r"\\s+", " ", value).strip()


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
            "🐈 <b>یه پیشی با موفقیت نجات پیدا کرد!</b> ✨\\n\\n"
            f"📍 <b>گروه:</b> {html.escape(str(title))}\\n\\n"
            "🛡 Jesus Self"
        )
        await client.send_message("me", body, parse_mode="html", link_preview=False)
        print(f"[SAVE CAT] confirmed rescue announced for chat={chat_id}")
        return True
    except Exception as exc:
        print(f"[SAVE CAT] success announcement failed: {type(exc).__name__}: {exc}")
        return False


async def _confirm_rescue_success(client, event):
    body = event.raw_text or ""
    if not _is_rescue_success(body):
        return False
    try:
        sender = await event.get_sender()
    except Exception as exc:
        print(f"[SAVE CAT] cannot verify success-message sender: {exc}")
        return False
    if not getattr(sender, "bot", False):
        return False
    try:
        chat_id = int(event.chat_id)
    except (TypeError, ValueError):
        return False

    _prune_pending_rescues()
    candidates = [
        key for key, item in _PENDING_RESCUES.items()
        if key[0] == chat_id and item["bot_id"] == getattr(sender, "id", None)
    ]
    message_id = getattr(event.message, "id", None)
    reply = getattr(event.message, "reply_to", None)
    reply_to_id = getattr(reply, "reply_to_msg_id", None)
    exact = [key for key in candidates if key[1] == message_id or (reply_to_id and key[1] == reply_to_id)]
    if len(exact) == 1:
        matched_key = exact[0]
    elif not exact and len(candidates) == 1:
        matched_key = candidates[0]
    else:
        if candidates:
            print(f"[SAVE CAT] success message could not be uniquely associated with a rescue: chat={chat_id}")
        return False

    _PENDING_RESCUES.pop(matched_key, None)
    print(f"[SAVE CAT] verified successful rescue: chat={chat_id}, source_message={matched_key[1]}")
    await _announce_rescue_success(client, chat_id)
    return True
'''
source = source.replace(marker, marker + helpers, 1)
start = source.index('async def _try_rescue(')
end = source.index('\\n\\nasync def global_scan_loop', start)
new_try = '''async def _try_rescue(client, chat_id, msg):
    """Click an explicit rescue button; announce only after bot confirmation."""
    key = (chat_id, msg.id)
    if key in _INFLIGHT or key in _CLICKED:
        return
    _INFLIGHT.add(key)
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
        print(f"[SAVE CAT] buttons available: {[getattr(b, 'text', '') for b in buttons]}")
        target = next((button for button in buttons if _is_rescue_button(button)), None)
        if target is None:
            print("[SAVE CAT] no explicitly labelled rescue button; refusing to click")
            return

        answer = None
        try:
            callback_data = getattr(target, "data", None)
            if callback_data is not None:
                from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
                peer = await client.get_input_entity(chat_id)
                answer = await client(GetBotCallbackAnswerRequest(peer=peer, msg_id=msg.id, data=callback_data))
            else:
                await target.click()
            _CLICKED.add(key)
            bot_id = getattr(msg, "sender_id", None)
            if bot_id is not None:
                _PENDING_RESCUES[key] = {"bot_id": bot_id, "clicked_at": time.monotonic()}
                _prune_pending_rescues()
            else:
                print("[SAVE CAT] clicked, but source bot ID is missing; cannot verify success")
            print(f"[SAVE CAT] rescue click submitted; awaiting success confirmation in chat={chat_id}, message={msg.id}")

            callback_text = getattr(answer, "message", None) if answer is not None else None
            if callback_text and _is_rescue_success(callback_text):
                _PENDING_RESCUES.pop(key, None)
                print(f"[SAVE CAT] callback returned explicit rescue success for chat={chat_id}")
                await _announce_rescue_success(client, chat_id)
        except Exception as exc:
            print(f"[SAVE CAT] rescue click failed: {type(exc).__name__}: {exc}")
            return
    finally:
        _INFLIGHT.discard(key)
'''
source = source[:start] + new_try + source[end:]
start = source.index('    @client.on(events.NewMessage(incoming=True))\\n    async def on_cat_message')
new_handler = '''    @client.on(events.NewMessage(incoming=True))
    async def on_cat_message(event: events.NewMessage.Event) -> None:
        try:
            # Announcements are based on an explicit positive response from Meowie.
            if await _confirm_rescue_success(client, event):
                return
            if not (SAVE_CAT_STATUS.get("active") or SAVE_CAT_STATUS.get("scanning")):
                return
            body = event.message.raw_text or ""
            if not any(word in body.casefold() for word in ("نجات", "گربه", "پیشی", "cat", "kitten")):
                return
            if not _has_rescue(event.message):
                return
            try:
                sender = await event.get_sender()
            except Exception as exc:
                print(f"[SAVE CAT] cannot verify rescue-button sender: {exc}")
                return
            if not getattr(sender, "bot", False):
                return
            print(f"[SAVE CAT] rescue button detected in {event.chat_id} msg_id={event.message.id}")
            await _try_rescue(client, event.chat_id, event.message)
        except Exception as exc:
            print(f"[SAVE CAT] handler error: {type(exc).__name__}: {exc}")

    @client.on(events.MessageEdited(incoming=True))
    async def on_edited_cat_message(event: events.MessageEdited.Event) -> None:
        await on_cat_message(event)
'''
source = source[:start] + new_handler
path.write_text(source, encoding='utf-8')
print('Updated rescue confirmation and announcement flow.')
Path(__file__).unlink()
'''
path_script = Path('_patch_save_cat.py')
path_script.write_text(helpers + new_try + new_handler if False else '''from pathlib import Path
''' + source, encoding='utf-8')
