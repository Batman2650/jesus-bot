"""Fridge auto-pilot (یخچال میویی).

Sends the fridge command on the user's interval, then processes the reply:
  - raw fish   -> click its button, then «بپز»، then confirm
  - cooked fish -> click its button, then the user's fish_mode (sell/cat)

No per-fish cook timers are tracked: the user's chosen interval is the only
schedule, so the DB is never hammered.
"""
import asyncio
import re

from telethon import events

from selfbot.config import config

FRIDGE_TASKS = {}  # chat_id -> asyncio.Task

RARITY_MARKERS = (
    ("legendary", ("افسانه ای", "افسانه‌ای", "اسطوره ای", "اسطوره‌ای", "legendary")),
    ("epic", ("حماسی", "حماسه ای", "حماسه‌ای", "epic")),
    ("rare", ("کمیاب", "نادر", "rare")),
    ("common", ("معمولی", "عادی", "معمول", "common")),
)

COOK_KEYWORDS = ("بپز", "بپخ", "پختن", "پخت", "cook", "روشن کردن اجاق")
CONFIRM_KEYWORDS = ("تایید", "تأیید", "بله", "آره", "بلی", "confirm", "yes", "ok")
MODE_KEYWORDS = {
    "sell": ("فروش ماهی", "بفروش", "فروش", "فروختن", "sell", "money"),
    "cat": ("بده پیشی بخوره", "بده به پیشی", "پیشی", "گربه", "غذا", "cat", "feed"),
    "fridge": ("یخچال", "بنداز تو یخچال", "ذخیره", "fridge", "store"),
}
BACK_KEYWORDS = ("بازگشت", "برگشت", "back")


def parse_interval(interval_str):
    try:
        parts = str(interval_str or "").strip().split(":")
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 1:
            return int(parts[0])
    except Exception:
        pass
    return None


def _norm(text):
    if not text:
        return ""
    value = str(text).lower().replace("ي", "ی").replace("ك", "ک")
    for ch in ("\u200c", "\u200d", "\u200e", "\u200f", "\ufeff", "ـ"):
        value = value.replace(ch, " ")
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    return re.sub(r"\s+", " ", value).strip()


def detect_rarity(text):
    norm = _norm(text)
    for rarity, markers in RARITY_MARKERS:
        for marker in markers:
            if _norm(marker) in norm:
                return rarity
    return "common"


def parse_fish_list(text):
    """Return [{'emoji','rarity','cooked'}, ...] in the order they appear."""
    if not text:
        return []
    out = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line or "|" not in line and "｜" not in line:
            continue
        if "خام" not in line and "پخته" not in line:
            continue
        m = re.search(r"^(\S+)\s*[|｜]\s*(.+?)\s*[|｜]\s*\((.*?)\)\s*$", line)
        if not m:
            continue
        emoji = m.group(1).strip()
        rarity_text = m.group(2).strip()
        state = m.group(3).strip()
        out.append({
            "emoji": emoji,
            "rarity": detect_rarity(rarity_text),
            "cooked": "پخته" in state,
        })
    return out


def flatten_buttons(msg):
    if msg is None:
        return []
    rows = getattr(msg, "buttons", None)
    if not rows:
        return []
    out = []
    try:
        for row in rows:
            for b in row:
                out.append(b)
    except Exception:
        return []
    return out


def find_button(buttons, keywords):
    for b in buttons:
        label = _norm(getattr(b, "text", ""))
        for kw in keywords:
            if _norm(kw) in label:
                return b
    return None


async def _click(client, chat_id, msg_id, button):
    if button is None:
        return False
    if hasattr(button, "click") and callable(button.click):
        try:
            await button.click()
            return True
        except Exception as e:
            print(f"[FRIDGE] button.click failed: {type(e).__name__}: {e}")
    data = getattr(button, "data", None)
    if data is None:
        return False
    try:
        from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
        peer = await client.get_input_entity(chat_id)
        await client(GetBotCallbackAnswerRequest(peer=peer, msg_id=msg_id, data=data))
        return True
    except Exception as e:
        print(f"[FRIDGE] callback failed: {type(e).__name__}: {e}")
        return False


async def _latest_bot_msg(client, chat_id, since_id, keywords=("یخچال",)):
    try:
        recent = await client.get_messages(chat_id, limit=8)
    except Exception:
        return None
    for m in recent:
        if m.id <= since_id:
            continue
        text = getattr(m, "raw_text", "") or ""
        if any(k in text for k in keywords):
            return m
    for m in recent:
        if m.reply_markup:
            return m
    return None


async def _find_fridge_msg(client, chat_id):
    try:
        recent = await client.get_messages(chat_id, limit=15)
    except Exception:
        return None
    for m in recent:
        text = getattr(m, "raw_text", "") or ""
        if "یخچال" in text and getattr(m, "reply_markup", None):
            return m
    return None


async def _action_with_confirm(client, chat_id, msg, button, confirm=True):
    """Click `button` on msg, then confirm if the bot asks."""
    ok = await _click(client, chat_id, msg.id, button)
    if not ok:
        return False
    await asyncio.sleep(1.2)
    if not confirm:
        return True
    try:
        recent = await client.get_messages(chat_id, limit=5)
    except Exception:
        recent = []
    for m in recent:
        if not m.reply_markup:
            continue
        confirm_btn = find_button(flatten_buttons(m), CONFIRM_KEYWORDS)
        if confirm_btn is not None:
            await _click(client, chat_id, m.id, confirm_btn)
            await asyncio.sleep(1.0)
            break
    return True


async def process_fridge_page(client, chat_id, fridge_msg, owner_id):
    """Cook raw fish, then sell/feed cooked fish on this fridge page."""
    from bot.database import get_fridge_post_mode
    try:
        post_mode = await get_fridge_post_mode(owner_id)
    except Exception:
        post_mode = "sell"
    if post_mode not in MODE_KEYWORDS:
        post_mode = "sell"

    msg = fridge_msg
    if msg is None:
        return

    # PASS 1 — cook EVERY raw fish first. Nothing is sold before cooking.
    cooked_positions = set()
    for _ in range(25):
        text = getattr(msg, "raw_text", "") or ""
        if "یخچال" not in text:
            break
        fish_list = parse_fish_list(text)
        buttons = flatten_buttons(msg)
        raw_idx = None
        for i, fish in enumerate(fish_list):
            if (not fish["cooked"]) and i < len(buttons) and i not in cooked_positions:
                raw_idx = i
                break
        if raw_idx is None:
            break
        try:
            await _click(client, chat_id, msg.id, buttons[raw_idx])
        except Exception as e:
            print(f"[FRIDGE] open raw fish failed: {e}")
            break
        await asyncio.sleep(1.4)
        detail = await _latest_bot_msg(client, chat_id, msg.id, keywords=())
        if detail is None:
            break
        cook_btn = find_button(flatten_buttons(detail), COOK_KEYWORDS)
        if cook_btn is None:
            back = find_button(flatten_buttons(detail), BACK_KEYWORDS)
            if back is not None:
                await _click(client, chat_id, detail.id, back)
            cooked_positions.add(raw_idx)
            await asyncio.sleep(1.0)
            nxt = await _find_fridge_msg(client, chat_id)
            if nxt is None:
                break
            msg = nxt
            continue
        await _action_with_confirm(client, chat_id, detail, cook_btn, confirm=True)
        cooked_positions.add(raw_idx)
        await asyncio.sleep(1.2)
        nxt = await _find_fridge_msg(client, chat_id)
        if nxt is None:
            break
        msg = nxt

    # PASS 2 — now act on COOKED fish using the user's chosen post-cook mode
    # (sell or feed-the-cat). Runs after cooking so a raw fish can never be sold.
    for _ in range(25):
        text = getattr(msg, "raw_text", "") or ""
        if "یخچال" not in text:
            break
        fish_list = parse_fish_list(text)
        buttons = flatten_buttons(msg)
        cooked_idx = None
        for i, fish in enumerate(fish_list):
            if fish["cooked"] and i < len(buttons):
                cooked_idx = i
                break
        if cooked_idx is None:
            break
        fish = fish_list[cooked_idx]
        mode = post_mode
        try:
            await _click(client, chat_id, msg.id, buttons[cooked_idx])
        except Exception as e:
            print(f"[FRIDGE] open cooked fish failed: {e}")
            break
        await asyncio.sleep(1.4)
        detail = await _latest_bot_msg(client, chat_id, msg.id, keywords=())
        if detail is None:
            break
        action_btn = find_button(flatten_buttons(detail), MODE_KEYWORDS[mode])
        if action_btn is None:
            print(f"[FRIDGE] no '{mode}' button on cooked fish {fish}")
            back = find_button(flatten_buttons(detail), BACK_KEYWORDS)
            if back is not None:
                await _click(client, chat_id, detail.id, back)
            break
        await _action_with_confirm(client, chat_id, detail, action_btn, confirm=True)
        await asyncio.sleep(1.2)
        nxt = await _find_fridge_msg(client, chat_id)
        if nxt is None:
            break
        msg = nxt


async def _fridge_cycle(client, chat_id, owner_id):
    try:
        sent = await client.send_message(chat_id, "یخچال میویی")
    except Exception as e:
        print(f"[FRIDGE] send error: {type(e).__name__}: {e}")
        return
    await asyncio.sleep(4)
    fridge_msg = None
    try:
        recent = await client.get_messages(chat_id, limit=6)
    except Exception:
        return
    for m in recent:
        if m.id <= sent.id:
            continue
        text = getattr(m, "raw_text", "") or ""
        if "یخچال" in text and getattr(m, "reply_markup", None):
            fridge_msg = m
            break
    if fridge_msg is None:
        print("[FRIDGE] no fridge reply detected")
        return
    try:
        await process_fridge_page(client, chat_id, fridge_msg, owner_id)
    except Exception as e:
        print(f"[FRIDGE] processing error: {type(e).__name__}: {e}")


async def fridge_loop_wrapper(client, chat_id, interval_str, owner_id, immediate=False):
    cooldown = parse_interval(interval_str)
    if not cooldown or cooldown <= 0:
        print(f"[FRIDGE] invalid interval {interval_str!r}")
        return
    if cooldown < 60:
        cooldown = 60
    loop = asyncio.get_event_loop()
    next_send = loop.time() if immediate else loop.time() + cooldown
    print(f"[FRIDGE] start chat={chat_id} owner={owner_id} cooldown={cooldown}s")
    while True:
        try:
            delay = next_send - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            while not client.is_connected():
                await asyncio.sleep(2)
            await _fridge_cycle(client, chat_id, owner_id)
            next_send += cooldown
            if next_send < loop.time():
                next_send = loop.time() + cooldown
        except asyncio.CancelledError:
            print(f"[FRIDGE] cancelled for {chat_id}")
            break
        except Exception as e:
            print(f"[FRIDGE ERROR] {type(e).__name__}: {e}")
            await asyncio.sleep(5)


def register(client) -> None:
    p = config.PREFIX
    ep = re.escape(p)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}تنظیم زمان یخچال\s+(\d+:\d+)$"))
    async def set_fridge_time(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        interval = event.pattern_match.group(1).strip()
        from bot.database import set_fridge_interval
        await set_fridge_interval(me.id, interval)
        total = parse_interval(interval) or 0
        await event.edit(
            f"✅ زمان یخچال روی **{interval}** (دقیقه:ثانیه) = هر **{total}** ثانیه تنظیم شد."
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}یخچال روشن$"))
    async def start_fridge(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import get_meow_target_db, get_fridge_interval, set_fridge_active
        target = await get_meow_target_db(me.id)
        interval = await get_fridge_interval(me.id)
        if not target or not target.get("chat_id"):
            await event.edit("⚠️ ابتدا چت مقصد را با `.تنظیم میویی` مشخص کنید.")
            return
        if not interval:
            await event.edit("⚠️ ابتدا زمان را با `.تنظیم زمان یخچال 1:0` تنظیم کنید.")
            return
        chat_id = int(target["chat_id"])
        if chat_id in FRIDGE_TASKS and not FRIDGE_TASKS[chat_id].done():
            await event.edit("⚠️ یخچال در این چت از قبل روشن است.")
            return
        for cid in list(FRIDGE_TASKS.keys()):
            t = FRIDGE_TASKS.pop(cid, None)
            if t and not t.done():
                t.cancel()
        await event.edit(
            f"✅ یخچال روشن شد.\n📍 مقصد: **{target['chat_title']}**\n⏱ تایم: **{interval}**"
        )
        FRIDGE_TASKS[chat_id] = asyncio.create_task(
            fridge_loop_wrapper(client, chat_id, interval, me.id, immediate=True)
        )
        await set_fridge_active(me.id, 1)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}یخچال خاموش$"))
    async def stop_fridge(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import set_fridge_active
        stopped = False
        for cid in list(FRIDGE_TASKS.keys()):
            t = FRIDGE_TASKS.pop(cid, None)
            if t and not t.done():
                t.cancel()
            stopped = True
        await set_fridge_active(me.id, 0)
        if stopped:
            await event.edit("❌ یخچال خاموش شد.")
        else:
            await event.edit("⚠️ یخچال روشن نبود.")
