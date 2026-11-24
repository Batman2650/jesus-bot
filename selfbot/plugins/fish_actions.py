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
    "sell": ("فروش ماهی", "فروش", "بفروش"),
    "cat": ("بده پیشی بخوره", "پیشی بخوره", "پیشی", "گربه", "بخور"),
    "fridge": ("بندازش تو یخچال", "یخچال", "ذخیره", "بنداز"),
}


def detect_rarity(text):
    if not text:
        return None
    # فقط خطی که شامل «سطح:» است را بررسی کن
    for line in text.splitlines():
        if "سطح:" in line or "سطح :" in line:
            # پاکسازی کاراکترهای اضافی
            line_clean = line.replace("‌", " ").replace("‎", "").replace("‏", "")
            for rarity, markers in RARITY_MARKERS:
                for marker in markers:
                    if marker in line_clean:
                        return rarity
    # اگر پیدا نشد، کل متن را بررسی کن (fallback)
    for rarity, markers in RARITY_MARKERS:
        for marker in markers:
            if marker in text:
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


def _pick_button(markup, mode):
    """Find the button matching the user's mode. If no match, pick the first button."""
    if not markup:
        return None
    kws = MODE_KEYWORDS.get(mode, MODE_KEYWORDS["sell"])
    # 1) Try keyword match by visible text
    for row in markup.rows:
        for b in row.buttons:
            lbl = getattr(b, "text", "") or ""
            for kw in kws:
                if kw in lbl:
                    return b
    # 2) If no keyword match, DO NOT click blindly — return None to avoid wrong clicks
    return None


async def _click_button(client, peer, msg_id, button):
    """Click using button.click() — handles peer and flood wait internally."""
    try:
        await button.click()
        return True
    except Exception as e:
        print(f"[FISH] button.click() failed: {type(e).__name__}: {e}")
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
    # Load per-user fish modes
    modes = {}
    try:
        from bot.database import get_fish_modes
        if owner_id is None:
            me = await client.get_me()
            owner_id = me.id
        modes = await get_fish_modes(owner_id)
    except Exception:
        pass
    mode = (modes or {}).get(rarity, "sell")
    print(f"[FISH] catch detected rarity={rarity} mode={mode} buttons={_all_buttons(markup)}")
    # 1) Try exact match from MODE_KEYWORDS
    btn = _pick_button(markup, mode)
    # 2) If no exact match, fallback to first button that contains any of the fish keywords
    if not btn:
        for row in markup.rows:
            for b in row.buttons:
                lbl = getattr(b, "text", "") or ""
                if any(kw in lbl for kw in ["ماهی", "پیشی", "یخچال"]):
                    btn = b
                    break
            if btn:
                break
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
