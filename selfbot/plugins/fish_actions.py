"""Fishing action helper: event-driven click on the Meowie bot reply.

We register a global NewMessage(incoming=True) handler once; when the bot
posts a catch message with rarity + inline buttons, we click immediately
(via raw GetBotCallbackAnswerRequest) BEFORE the fish escapes.
"""
import asyncio

RARITY_MARKERS = (
    ("legendary", ("افسانه‌ای", "افسانه ای", "افسانه", "اسطوره‌ای", "اسطوره ای")),
    ("epic", ("حماسی",)),
    ("rare", ("کمیاب", "کمیاب‌")),
    ("common", ("معمولی", "عادی")),
)

MODE_KEYWORDS = {
    "sell": ("فروش ماهی", "بفروش ماهی", "فروش", "بفروش", "فروختن", "sell"),
    "cat": ("بده پیشی بخوره", "دادن به پیشی", "پیشی بخوره", "به پیشی", "پیشی", "گربه", "cat"),
    "fridge": ("بندازش تو یخچال", "بنداز تو یخچال", "انداختن تو یخچال", "داخل یخچال", "در یخچال", "یخچال", "ذخیره", "انبار", "fridge"),
}


import re
import unicodedata


def _normalize_text(text):
    """Normalize Persian/Arabic text before matching button labels."""
    if not text:
        return ""
    value = str(text).lower()
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = value.replace("ۀ", "ه").replace("ة", "ه")
    for char in ("\u200c", "\u200d", "\u200e", "\u200f", "\ufeff", "ـ"):
        value = value.replace(char, " ")
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    value = "".join(ch if ch.isalnum() or ch.isspace() or ch == "_" else " " for ch in value)
    return re.sub(r"\s+", " ", value).strip()


def detect_rarity(text):
    clean_text = _normalize_text(text)
    if not clean_text:
        return None
    for rarity, markers in RARITY_MARKERS:
        for marker in markers:
            if _normalize_text(marker) in clean_text:
                return rarity
    return None


def _all_buttons(markup):
    out = []
    if not markup:
        return out
    for row in markup.rows:
        for button in row.buttons:
            out.append(getattr(button, "text", "") or "")
    return out


def _keyword_score(label, keyword):
    """Match a complete word/phrase, never an accidental substring."""
    phrase = _normalize_text(keyword)
    if not label or not phrase:
        return 0
    pattern = r"(?<!\w)" + re.escape(phrase) + r"(?!\w)"
    if not re.search(pattern, label, flags=re.UNICODE):
        return 0
    score = len(phrase) + 20 * (len(phrase.split()) - 1)
    if label == phrase:
        score += 1000
    return score


def _classify_button(label):
    """Return (mode, score) only when the label clearly identifies one action."""
    scores = {
        candidate: max(
            (_keyword_score(label, keyword) for keyword in keywords),
            default=0,
        )
        for candidate, keywords in MODE_KEYWORDS.items()
    }
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    if not ranked or ranked[0][1] == 0:
        return None, 0
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None, 0
    return ranked[0]


def _pick_button(markup, mode):
    """Pick one unique button classified as the configured action."""
    if not markup or mode not in MODE_KEYWORDS:
        return None

    candidates = []
    for row in markup.rows:
        for button in row.buttons:
            label = _normalize_text(getattr(button, "text", ""))
            matched_mode, score = _classify_button(label)
            if matched_mode == mode:
                candidates.append((score, button))

    if not candidates:
        return None

    best_score = max(score for score, _ in candidates)
    best = [button for score, button in candidates if score == best_score]
    if len(best) != 1:
        print(f"[FISH] ambiguous {mode} buttons ({len(best)} equally strong matches); refusing to click")
        return None
    return best[0]


async def _click_button(client, peer, msg_id, button):
    """Invoke a Telegram inline callback using its original callback data."""
    callback_data = getattr(button, "data", None)
    if callback_data is None:
        print(f"[FISH] selected button has no callback data: {getattr(button, 'text', '?')}")
        return False
    try:
        from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
        input_peer = await client.get_input_entity(peer)
        answer = await client(GetBotCallbackAnswerRequest(
            peer=input_peer,
            msg_id=msg_id,
            data=callback_data,
        ))
        if getattr(answer, "message", None):
            print(f"[FISH] callback response: {answer.message}")
        return True
    except Exception as exc:
        print(f"[FISH] callback click failed: {type(exc).__name__}: {exc}")
        return False


async def handle_catch(client, chat_id, sent_msg_id, modes, timeout=40):
    """Kept for compatibility — the event-driven handler does the real work.
    This simply returns after a short wait so callers don't hang."""
    await asyncio.sleep(2)
    return {"rarity": None, "mode": None, "action": "event-driven"}


async def try_click_now(client, chat_id, msg, owner_id=None):
    """Click the correct mode button on a catch message RIGHT NOW. Returns True if clicked."""
    text = getattr(msg, "text", "") or ""
    markup = getattr(msg, "reply_markup", None)
    rarity = detect_rarity(text)
    if not rarity or not markup:
        return False
    # Load the exact per-user action. Never guess a mode when the database fails.
    try:
        from bot.database import get_fish_modes
        if owner_id is None:
            me = await client.get_me()
            owner_id = me.id
        modes = await get_fish_modes(owner_id)
    except Exception as exc:
        print(f"[FISH] cannot read saved fish modes; refusing to click: {type(exc).__name__}: {exc}")
        return False

    mode = (modes or {}).get(rarity)
    if mode not in MODE_KEYWORDS:
        print(f"[FISH] invalid or missing configured mode for {rarity}: {mode!r}; refusing to guess")
        return False
    print(f"[FISH] catch detected rarity={rarity} mode={mode} buttons={_all_buttons(markup)}")
    # Try exact match from MODE_KEYWORDS
    btn = _pick_button(markup, mode)
    if not btn:
        print("[FISH] no matching button!")
        return False
    # Only 1 attempt (avoid flood wait)
    ok = await _click_button(client, chat_id, msg.id, btn)
    if ok:
        print(f"[FISH] click OK on '{getattr(btn, 'text', '?')}' for {rarity}/{mode}")
    else:
        print(f"[FISH] click failed for {rarity}/{mode}")
    return ok
