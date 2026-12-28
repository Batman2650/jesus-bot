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

FRIDGE_TASKS = {}  # key = (user_id, chat_id) -> asyncio.Task


def _fridge_key(uid, chat_id):
    return (int(uid), int(chat_id))

RARITY_MARKERS = (
    ("legendary", ("افسانه ای", "افسانه‌ای", "اسطوره ای", "اسطوره‌ای", "legendary")),
    ("epic", ("حماسی", "حماسه ای", "حماسه‌ای", "epic")),
    ("rare", ("کمیاب", "نادر", "rare")),
    ("common", ("معمولی", "عادی", "معمول", "common")),
)

COOK_KEYWORDS = ("بپز", "بپخ", "بپوخ", "بپوخش", "پخته کن", "پختن", "پخت", "بپزیش", "بپزین", "بپزه", "بپزد", "cook", "روشن کردن اجاق", "آشپزی")
CONFIRM_KEYWORDS = (
    "تایید", "تأیید", "تايید", "بله", "آره", "اره", "بلی", "باشه",
    "confirm", "yes", "ok", "accept", "proceed",
    "✅", "☑", "✔", "✓", "🟢", "👍", "تیک", "green",
)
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
    for ch in ("\u200c", "\u200d", "\u200e", "\u200f", "\ufeff", "ـ", "\ufe0f", "\ufe0e"):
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


_CANCEL_MARKERS = ("لغو", "انصراف", "بیخیال", "cancel", "no", "❌", "✖", "×", "✗")
_CONFIRM_BODY_MARKERS = (
    "با تایید", "با تایید", "تایید", "تأیید", "شروع به پختن",
    "شروع به پخت", "شروع پختن", "پختن این ماهی", "پخت ماهی",
)


def _is_cancel_button(b):
    label = _norm(getattr(b, "text", ""))
    return any(_norm(m) in label for m in _CANCEL_MARKERS)


def _pick_confirm_by_body(buttons, body_text):
    """Fallback: the bot's confirm prompt («❗️ با تایید …») has two buttons
    (green check left, red cross right). If labels are emojis/custom emojis
    that don't match keywords, pick the leftmost non-cancel button."""
    body = _norm(body_text or "")
    if not any(_norm(m) in body for m in _CONFIRM_BODY_MARKERS):
        return None
    if not buttons:
        return None
    for b in buttons:
        if not _is_cancel_button(b):
            return b
    return buttons[0]


async def _click(client, chat_id, msg_id, button):
    """Click an inline button, retrying on FloodWait."""
    if button is None:
        return False
    data = getattr(button, "data", None)
    _last_exc = None
    for _attempt in range(5):
        try:
            if hasattr(button, "click") and callable(button.click):
                await button.click()
                return True
            if data is None:
                return False
            from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
            peer = await client.get_input_entity(chat_id)
            await client(GetBotCallbackAnswerRequest(peer=peer, msg_id=msg_id, data=data))
            return True
        except Exception as e:
            _last_exc = e
            print(f"[FRIDGE] click attempt {_attempt + 1}/5 failed: {type(e).__name__}: {e}")
            _wait = getattr(e, "seconds", None)
            if _wait:
                try:
                    _wait = min(float(_wait), 30.0)
                except Exception:
                    _wait = 5.0
                await asyncio.sleep(_wait + 0.5)
            else:
                await asyncio.sleep(0.1)
    print(f"[FRIDGE] click failed after 5 attempts: {_last_exc!r}")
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
    """Click `button` on msg, then confirm if the bot asks.

    The bot replies with a confirmation prompt either as a NEW message or by
    editing the SAME message. We poll for up to ~6 seconds (a single 1.2s
    sleep was sometimes too early, so the «✅» green-check button was missed
    and cooking never started).
    """
    ok = await _click(client, chat_id, msg.id, button)
    if not ok:
        return False
    if not confirm:
        await asyncio.sleep(1.0)
        return True

    confirm_clicked = False
    for _try in range(8):  # up to ~12 seconds, light polling (no flood)
        await asyncio.sleep(1.5)
        # 1) Same message edited in place?
        try:
            refreshed = await client.get_messages(chat_id, ids=msg.id)
        except Exception:
            refreshed = None
        msgs = []
        if refreshed is not None and getattr(refreshed, "reply_markup", None):
            msgs.append(refreshed)
        # 2) A brand-new confirmation message?
        try:
            recent = await client.get_messages(chat_id, limit=4)
        except Exception:
            recent = []
        for m in recent or []:
            if m is None or not getattr(m, "reply_markup", None):
                continue
            if not msgs or m.id != msgs[0].id:
                msgs.append(m)

        for m in msgs:
            btns = flatten_buttons(m)
            confirm_btn = find_button(btns, CONFIRM_KEYWORDS)
            if confirm_btn is None:
                confirm_btn = _pick_confirm_by_body(btns, getattr(m, "raw_text", "") or "")
            if confirm_btn is not None:
                clicked = await _click(client, chat_id, m.id, confirm_btn)
                print(f"[FRIDGE] confirm clicked='{getattr(confirm_btn, 'text', '?')}' ok={clicked} msg={m.id}")
                if clicked:
                    confirm_clicked = True
                await asyncio.sleep(0.8)
                break
        if confirm_clicked:
            break

    if not confirm_clicked:
        print("[FRIDGE] no confirmation prompt detected after action")
    return True


async def process_fridge_page(client, chat_id, fridge_msg, owner_id):
    """Handle EXACTLY ONE fish per call. Called once per user-specified interval.

    Decision per cycle:
      - If there is at least one RAW fish, cook it (first priority).
      - Otherwise, take a COOKED fish and either sell it or feed the cat,
        depending on the user's saved `fridge_post_mode`.

    Cooking takes variable time and the user's interval is the natural pacer,
    so this plugin never rapid-fires on a big fridge. The next cycle will see
    the fish we just cooked as (پخته شده) and will then act on it.
    """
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

    text = getattr(msg, "raw_text", "") or ""
    if "یخچال" not in text:
        return
    fish_list = parse_fish_list(text)
    buttons = flatten_buttons(msg)
    if not fish_list or not buttons:
        return

    # Prefer a raw fish (must be cooked first). Otherwise pick a cooked one.
    raw_idx = None
    cooked_idx = None
    for i, fish in enumerate(fish_list):
        if i >= len(buttons):
            break
        if (not fish["cooked"]) and raw_idx is None:
            raw_idx = i
        elif fish["cooked"] and cooked_idx is None:
            cooked_idx = i

    # Act on an already-cooked fish first (sell/feed); only cook when none is
    # cooked. This alternates cook → act → cook → act across cycles and never
    # gets stuck cooking every raw fish forever without acting on any.
    target_idx = cooked_idx if cooked_idx is not None else raw_idx
    if target_idx is None:
        # Nothing to do on this page
        return
    target_fish = fish_list[target_idx]

    try:
        await _click(client, chat_id, msg.id, buttons[target_idx])
    except Exception as e:
        print(f"[FRIDGE] open fish failed: {e}")
        return
    await asyncio.sleep(1.4)

    # The bot may answer with a NEW message OR by editing the fridge message
    # in place. Wait briefly and pick whichever shows the detail keyboard.
    detail = None
    for _try in range(4):
        try:
            refreshed = await client.get_messages(chat_id, ids=msg.id)
        except Exception:
            refreshed = None
        if refreshed is not None and getattr(refreshed, "reply_markup", None):
            rtext = getattr(refreshed, "raw_text", "") or ""
            # Detail page is no longer the fish LIST (no «|»-per-line rows).
            if not parse_fish_list(rtext):
                detail = refreshed
                break
        cand = await _latest_bot_msg(client, chat_id, msg.id, keywords=())
        if cand is not None:
            detail = cand
            break
        await asyncio.sleep(0.6)
    if detail is None:
        return

    # 1) Raw fish → cook only (one action this cycle).
    if not target_fish["cooked"]:
        cook_btn = find_button(flatten_buttons(detail), COOK_KEYWORDS)
        if cook_btn is not None:
            await _action_with_confirm(client, chat_id, detail, cook_btn, confirm=True)
            print(f"[FRIDGE] cooked one {target_fish['rarity']} fish (cycle complete)")
            return
        # No cook button on a 'raw' labelled fish? Fall through to action.

    # 2) Cooked fish (or raw with no cook button) → sell/feed per user mode.
    action_btn = find_button(flatten_buttons(detail), MODE_KEYWORDS[post_mode])
    if action_btn is None:
        back = find_button(flatten_buttons(detail), BACK_KEYWORDS)
        if back is not None:
            await _click(client, chat_id, detail.id, back)
        print(f"[FRIDGE] no '{post_mode}' button on fish {target_fish}")
        return
    await _action_with_confirm(client, chat_id, detail, action_btn, confirm=True)
    print(f"[FRIDGE] {post_mode} one {target_fish['rarity']} fish (cycle complete)")


async def _fridge_cycle(client, chat_id, owner_id):
    try:
        sent = await client.send_message(chat_id, "یخچال میویی")
    except Exception as e:
        print(f"[FRIDGE] send error: {type(e).__name__}: {e}")
        return
    fridge_msg = None
    for _ in range(10):
        await asyncio.sleep(1)
        try:
            recent = await client.get_messages(chat_id, limit=6)
        except Exception:
            continue
        for m in recent:
            if m.id <= sent.id:
                continue
            text = getattr(m, "raw_text", "") or ""
            if "یخچال" in text and getattr(m, "reply_markup", None):
                fridge_msg = m
                break
        if fridge_msg is not None:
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
    try:
        while True:
            try:
                try:
                    from bot.anti_rip import is_quiet as _is_q
                    if owner_id and _is_q(owner_id):
                        await asyncio.sleep(15)
                        continue
                except Exception:
                    pass
                # ── Active flag check inside the loop
                try:
                    from bot.database import get_fridge_active
                    if not await get_fridge_active(owner_id):
                        print(f"[FRIDGE] active flag off for uid={owner_id}; exiting")
                        return
                except Exception:
                    pass
                # ── Re-read latest interval so user changes take effect live
                try:
                    from bot.database import get_fridge_interval as _gfi
                    _iv = await _gfi(owner_id)
                    if _iv:
                        _cool = parse_interval(_iv)
                        if _cool and _cool > 0 and _cool != cooldown:
                            if _cool < 60:
                                _cool = 60
                            print(f"[FRIDGE] interval changed {cooldown}s -> {_cool}s")
                            cooldown = _cool
                            next_send = loop.time() + cooldown
                except Exception:
                    pass
                delay = next_send - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                _wait = 0
                while not client.is_connected() and _wait < 60:
                    await asyncio.sleep(2)
                    _wait += 2
                if not client.is_connected():
                    await asyncio.sleep(30)
                    next_send = loop.time() + cooldown
                    continue
                await _fridge_cycle(client, chat_id, owner_id)
                # Schedule next cycle AFTER this one completes → no drift
                next_send = loop.time() + cooldown
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[FRIDGE ERROR] {type(e).__name__}: {e}")
                await asyncio.sleep(5)
                next_send = loop.time() + cooldown
    except asyncio.CancelledError:
        print(f"[FRIDGE] cancelled for uid={owner_id} chat={chat_id}")
        raise


def register(client) -> None:
    p = config.PREFIX
    ep = re.escape(p)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}تنظیم[\s\u200c]+زمان[\s\u200c]+یخچال[\s\u200c]+(\d+:\d+)[\s\u200c]*$"))
    async def set_fridge_time(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        interval = event.pattern_match.group(1).strip()
        from bot.database import set_fridge_interval
        await set_fridge_interval(me.id, interval)
        total = parse_interval(interval) or 0
        await event.edit(
            f"✅ زمان یخچال روی **{interval}** (دقیقه:ثانیه) = هر **{total}** ثانیه تنظیم شد."
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}یخچال(?:[\s\u200c]*میویی)?[\s\u200c]*(?:روشن|روشنش[\s\u200c]*کن)[\s\u200c]*$"))
    async def start_fridge(event: events.NewMessage.Event) -> None:
        try:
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
            key = _fridge_key(me.id, chat_id)
            if key in FRIDGE_TASKS and not FRIDGE_TASKS[key].done():
                await event.edit("⚠️ یخچال در این چت از قبل روشن است.")
                return
            for k in list(FRIDGE_TASKS.keys()):
                try:
                    _uid = int(k[0]) if (isinstance(k, tuple) and len(k) == 2) else None
                except Exception:
                    _uid = None
                if _uid != int(me.id):
                    continue
                t = FRIDGE_TASKS.pop(k, None)
                if t and not t.done():
                    t.cancel()
            await event.edit(
                f"✅ یخچال روشن شد.\n📍 مقصد: **{target['chat_title']}**\n⏱ تایم: **{interval}**"
            )
            await set_fridge_active(me.id, 1)
            FRIDGE_TASKS[key] = asyncio.create_task(
                fridge_loop_wrapper(client, chat_id, interval, me.id, immediate=True)
            )
        except Exception as exc:
            print(f"[FRIDGE] start_fridge error: {type(exc).__name__}: {exc}")
            try:
                await event.edit(f"❌ خطا در روشن کردن یخچال: {type(exc).__name__}")
            except Exception:
                pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}یخچال(?:[\s\u200c]*میویی)?[\s\u200c]*(?:خاموش|خاموشش[\s\u200c]*کن)[\s\u200c]*$"))
    async def stop_fridge(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import set_fridge_active
        stopped = False
        for k in list(FRIDGE_TASKS.keys()):
            try:
                _uid = int(k[0]) if (isinstance(k, tuple) and len(k) == 2) else None
            except Exception:
                _uid = None
            if _uid != int(me.id):
                continue
            t = FRIDGE_TASKS.pop(k, None)
            if t and not t.done():
                t.cancel()
            stopped = True
        await set_fridge_active(me.id, 0)
        if stopped:
            await event.edit("❌ یخچال خاموش شد.")
        else:
            await event.edit("⚠️ یخچال روشن نبود.")

    # ── Resume on client start ──
    async def _resume_fridge():
        for _ in range(90):
            try:
                if client.is_connected():
                    break
            except Exception:
                pass
            await asyncio.sleep(1)
        try:
            me = await client.get_me()
            from bot.database import (
                get_fridge_active, get_fridge_interval, get_meow_target_db,
            )
            if not await get_fridge_active(me.id):
                return
            interval = await get_fridge_interval(me.id)
            target = await get_meow_target_db(me.id)
            if not interval or not target or not target.get('chat_id'):
                return
            chat_id = int(target['chat_id'])
            key = _fridge_key(me.id, chat_id)
            old = FRIDGE_TASKS.pop(key, None)
            if old and not old.done():
                try:
                    old.cancel()
                except Exception:
                    pass
            FRIDGE_TASKS[key] = asyncio.create_task(
                fridge_loop_wrapper(client, chat_id, interval, me.id, immediate=False)
            )
            print(f"[FRIDGE] resumed loop for uid={me.id} chat={chat_id} interval={interval}")
        except Exception as exc:
            print(f"[FRIDGE] resume failed: {type(exc).__name__}: {exc}")

    asyncio.create_task(_resume_fridge())
