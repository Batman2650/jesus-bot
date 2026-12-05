"""Khamenei attack plugin: automated attacks on @seyed_ali_khamenei_bot.

Features:
- DB-driven attack toggle (khamenei_attack_active)
- Layout scan: sends "چیدمان" to bot, parses layout buttons, saves list
- Allies list: during target detection, if group name matches ally -> clicks next-search
- Limit cap: stops the attack loop after N confirmed attacks
- Limit prompt: requests cap from user in Saved Messages
"""
import asyncio
import json
import logging
import re as _re
from telethon import events
from selfbot.config import config

log = logging.getLogger("selfbot.khamenei")

TARGET_BOT = "seyed_ali_khamenei_bot"

# State tracker per user_id: { user_id: {"state": str, "layout": str, "count": int} }
ATTACK_STATES = {}

# Pending limit prompt flag (per uid)
_PENDING_LIMIT = {}

# Scan watchdog timestamps (uid -> monotonic time)
_SCAN_STARTED = {}

# Watchdog limits
_ATTACK_STUCK_SECONDS = 5
_SCAN_TIMEOUT_SECONDS = 90

# Cache the selfbot's own user id (avoids repeated, expensive get_me() network calls).
_MY_UID = None
_MY_UID_CLIENT = None


async def _get_uid(client):
    """Return (and cache) the logged-in user's id."""
    global _MY_UID, _MY_UID_CLIENT
    if _MY_UID is not None and _MY_UID_CLIENT is client:
        return _MY_UID
    try:
        me = await client.get_me()
        _MY_UID = me.id
        _MY_UID_CLIENT = client
        return _MY_UID
    except Exception:
        return _MY_UID

S_IDLE = "idle"
S_GLOBAL = "waiting_global"
S_SEARCH = "waiting_search"
S_START = "waiting_start"
S_LAYOUT_CHOICE = "waiting_layout_choice"
S_LAYOUT_NAME = "waiting_layout_name"
S_BUY_AMMO = "waiting_buy_ammo"
S_CONFIRM = "waiting_confirm"
S_DONE = "done"

_LAYOUT_EXCLUDE = (
    "بازگشت", "خروج", "افزودن", "چیدمان جدید", "جدید", "ایجاد", "حذف", "کپی", "ویرایش",
    "استفاده از چیدمان", "چیدمان برگزیده", "خرید", "شلیک", "بله", "خیر", "تایید", "تأیید",
    "جستجو", "جستجوی", "شروع حمله", "منو", "لغو", "انصراف", "جستجوگر",
)
_ALLY_NEXT_KEYWORDS = ("جستجوی بعدی", "جستجو بعدی", "بعدی", "رد کردن", "skip")


def _norm(text: str) -> str:
    v = str(text or "").casefold()
    v = (v.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
         .replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
         .replace("ة", "ه").replace("ۀ", "ه")
         .replace("ؤ", "و").replace("ئ", "ی"))
    for ch in ("\u200c", "\u200d", "\u200e", "\u200f", "\ufeff", "ـ"):
        v = v.replace(ch, " ")
    v = _re.sub(r"[\u064b-\u065f\u0670]", "", v)
    v = _re.sub(r"[\U0001F000-\U0010FFFF]", "", v)
    return _re.sub(r"\s+", " ", v).strip()


def _get_state(uid):
    return ATTACK_STATES.get(uid, {}).get("state", S_IDLE)


def _set_state(uid, state, layout=None):
    import time as _t
    st = ATTACK_STATES.setdefault(uid, {"state": S_IDLE, "layout": None, "count": 0})
    st["state"] = state
    st["_state_at"] = _t.monotonic()
    if layout is not None:
        st["layout"] = layout


async def _click_by_text(uid, message, texts):
    """Clicks the first button whose normalized text contains any of the targets (also normalized)."""
    if not message.buttons:
        return False
    import time as _t
    for row in message.buttons:
        for btn in row:
            raw = btn.text or ""
            btn_norm = _norm(raw)
            if not btn_norm:
                continue
            for target in texts:
                if _norm(target) in btn_norm:
                    try:
                        await btn.click(timeout=3)
                        st = ATTACK_STATES.get(uid, {})
                        st["_restart_count"] = 0
                        st["_state_at"] = _t.monotonic()
                    except asyncio.TimeoutError:
                        st = ATTACK_STATES.get(uid, {})
                        st["_restart_count"] = 0
                        st["_state_at"] = _t.monotonic()
                        log.info(f"Click timeout on '{raw}' (click likely sent)")
                    except Exception as e:
                        log.warning(f"Click failed on '{raw}': {e}")
                        continue
                    log.info(f"Clicked '{raw}' (matched '{target}')")
                    return True
    return False


async def _click_advance(message, texts, uid, new_state):
    """Click a button and set state BEFORE clicking to avoid race with bot replies.
    Reverts state if the click raises, so a failed click never advances the state machine."""
    if not message.buttons:
        return False
    prev = _get_state(uid)
    import time as _t
    for row in message.buttons:
        for btn in row:
            raw = btn.text or ""
            btn_norm = _norm(raw)
            if not btn_norm:
                continue
            for target in texts:
                if _norm(target) in btn_norm:
                    _set_state(uid, new_state)
                    try:
                        await btn.click(timeout=3)
                        st = ATTACK_STATES.get(uid, {})
                        st["_restart_count"] = 0
                        st["_state_at"] = _t.monotonic()
                        log.info(f"[{uid}] Clicked '{raw}' -> {new_state}")
                        return True
                    except asyncio.TimeoutError:
                        st = ATTACK_STATES.get(uid, {})
                        st["_restart_count"] = 0
                        st["_state_at"] = _t.monotonic()
                        log.info(f"[{uid}] Click timeout on '{raw}' (click likely sent) -> {new_state}")
                        return True
                    except Exception as e:
                        log.warning(f"[{uid}] Click failed on '{raw}': {e}")
                        _set_state(uid, prev)
                        continue
    return False


def _extract_group_name(text: str):
    """Extract 'در گروه: X' from a target message. Returns None if not found."""
    if not text:
        return None
    m = _re.search(r"در\s*گروه\s*[:：]\s*(.+?)(?:\n|$)", text)
    if m:
        return m.group(1).strip()
    return None


async def _is_ally_group(uid, group_name: str) -> bool:
    if not group_name:
        return False
    try:
        from bot.database import get_khamenei_allies
        allies = await get_khamenei_allies(uid)
    except Exception:
        return False
    g = _norm(group_name)
    if not g:
        return False
    for a in allies:
        n = _norm(a["name"] if isinstance(a, dict) else a)
        if not n:
            continue
        if n == g or n in g or g in n:
            return True
    return False


async def _send_saved(client, text, uid=None, force_saved=False):
    """Send a notification to the chat where the user opened .پنل (or to Saved Messages if force_saved=True)."""
    target = None
    if force_saved:
        target = "me"
    else:
        try:
            if uid is None:
                try:
                    me = await client.get_me()
                    uid = me.id
                except Exception:
                    uid = None
            if uid is not None:
                from bot.database import get_panel_chat_id
                target = await get_panel_chat_id(uid)
        except Exception as exc:
            log.warning(f"could not resolve panel chat: {exc}")
        if target is None:
            target = "me"
    try:
        await client.send_message(target, text, parse_mode="html", link_preview=False)
    except Exception as exc:
        log.warning(f"notification send failed to {target}: {exc}")
        if target != "me":
            try:
                await client.send_message("me", text, parse_mode="html", link_preview=False)
            except Exception:
                pass


async def _start_attack(client, uid):
    from bot.database import get_khamenei_layout, reset_khamenei_attack_count, set_khamenei_attack_active
    layout = await get_khamenei_layout(uid)
    if not layout:
        _set_state(uid, S_IDLE)
        try:
            await set_khamenei_attack_active(uid, False)
        except Exception:
            pass
        try:
            await _send_saved(client, "⚠️ برای شروع اتک سراسری ابتدا از پنل یک چیدمان انتخاب کنید.", uid=uid)
        except Exception:
            pass
        return
    try:
        await reset_khamenei_attack_count(uid)
    except Exception:
        pass
    _set_state(uid, S_GLOBAL, layout)
    ATTACK_STATES[uid]["count"] = 0
    try:
        await client.send_message(TARGET_BOT, "حمله")
        log.info(f"[{uid}] Attack started")
    except Exception as e:
        log.exception(f"[{uid}] Failed to send attack command: {e}")
        _set_state(uid, S_IDLE)
        try:
            await set_khamenei_attack_active(uid, False)
        except Exception:
            pass
        try:
            await _send_saved(client, f"⚠️ ارسال فرمان شروع به ربات ناموفق بود: {e}", uid=uid)
        except Exception:
            pass


def _stop_attack(uid):
    ATTACK_STATES.pop(uid, None)
    # Always clear DB active flag on stop
    try:
        from bot.database import set_khamenei_attack_active  # noqa
    except Exception:
        pass


async def _sync_loop(client):
    """Polls DB every 3s for attack-active / limit-prompt / scan-request flags."""
    while True:
        try:
            await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            break
        try:
            uid = await _get_uid(client)
        except Exception:
            continue
        if uid is None:
            continue
        try:
            from bot.database import (
                get_khamenei_settings, set_khamenei_attack_active,
                set_khamenei_limit_prompt, set_khamenei_scan_state,
            )
            settings = await get_khamenei_settings(uid)
            active = bool(settings['khamenei_attack_active']) if settings else False
            cur = _get_state(uid)
            if active and cur == S_IDLE:
                await _start_attack(client, uid)
            elif (not active) and cur != S_IDLE:
                _stop_attack(uid)

            # limit prompt (fires immediately into the user's panel chat)
            lp = bool(settings['khamenei_limit_prompt']) if settings else False
            if lp:
                await set_khamenei_limit_prompt(uid, 0)
                _PENDING_LIMIT[uid] = True
                await _send_saved(client, "🚦 <b>لطفا کاپ توقف حملات را وارد کنید</b>\n\nعدد کاپ را همین‌جا بفرستید (مثلاً <code>4500</code>).", uid=uid)
                # also notify panel chat directly if different from saved fallback
                try:
                    from bot.database import get_panel_chat_id
                    pcid = await get_panel_chat_id(uid)
                    if pcid:
                        await client.send_message(pcid, "🚦 <b>لطفا کاپ توقف حملات را وارد کنید</b>\n\nعدد کاپ را همین‌جا بفرستید (مثلاً <code>4500</code>).", parse_mode="html")
                except Exception:
                    pass

            # scan request
            ss = settings['khamenei_scan_state'] if settings else None
            if ss == "requested":
                await set_khamenei_scan_state(uid, "scanning")
                import time as _t
                _SCAN_STARTED[uid] = _t.monotonic()
                try:
                    await client.send_message(TARGET_BOT, "چیدمان")
                    log.info(f"[{uid}] Sent 'چیدمان' to bot for scan")
                except Exception as exc:
                    log.warning(f"[{uid}] scan send failed: {exc}")
                    await set_khamenei_scan_state(uid, "failed")
                    _SCAN_STARTED.pop(uid, None)
            elif ss == "scanning":
                import time as _t
                started = _SCAN_STARTED.get(uid)
                now = _t.monotonic()
                if started is None:
                    _SCAN_STARTED[uid] = now
                elif now - started > _SCAN_TIMEOUT_SECONDS:
                    _SCAN_STARTED.pop(uid, None)
                    await set_khamenei_scan_state(uid, "failed")
                    try:
                        await _send_saved(client, "⚠️ اسکن چیدمان تایم‌اوت شد. دوباره از پنل امتحان کنید.", uid=uid)
                    except Exception:
                        pass

            # Stuck-attack watchdog: restart from global instead of stopping
            cur2 = _get_state(uid)
            if cur2 != S_IDLE:
                import time as _t2
                st = ATTACK_STATES.get(uid, {})
                state_at = st.get("_state_at", 0)
                if state_at and (_t2.monotonic() - state_at) > _ATTACK_STUCK_SECONDS:
                    restart_count = st.get("_restart_count", 0)
                    if restart_count >= 10:
                        log.error(f"[{uid}] stuck in {cur2}, restart count={restart_count}, giving up")
                        _stop_attack(uid)
                        try:
                            await set_khamenei_attack_active(uid, False)
                        except Exception:
                            pass
                        try:
                            await _send_saved(client, f"⚠️ اتک سراسری پس از ۱۰ بار تلاش مجدد متوقف شد (مرحله: {cur2}).", uid=uid, force_saved=True)
                        except Exception:
                            pass
                    else:
                        log.warning(f"[{uid}] stuck in {cur2} > {_ATTACK_STUCK_SECONDS}s; restarting ({restart_count+1}/10)")
                        try:
                            from bot.database import get_khamenei_layout
                            layout = await get_khamenei_layout(uid)
                            if not layout:
                                # cannot restart without layout
                                _stop_attack(uid)
                                try:
                                    await set_khamenei_attack_active(uid, False)
                                except Exception:
                                    pass
                                continue
                            # Reset counter and re-send حمله to restart from main menu
                            ATTACK_STATES[uid]["_restart_count"] = restart_count + 1
                            ATTACK_STATES[uid]["_last_sig"] = None
                            _set_state(uid, S_GLOBAL, layout)
                            await client.send_message(TARGET_BOT, "حمله")
                            log.info(f"[{uid}] restart: sent 'حمله' to bot")
                        except Exception as exc:
                            log.warning(f"[{uid}] restart failed: {exc}")
        except Exception as exc:
            log.warning(f"sync loop error: {exc}")


def register(client) -> None:
    p = config.PREFIX
    _ep = _re.escape(p)

    # background sync
    try:
        asyncio.create_task(_sync_loop(client))
    except Exception as exc:
        log.warning(f"cannot start sync loop: {exc}")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}حمله سراسری$"))
    async def start_attack(event: events.NewMessage.Event) -> None:
        uid = event.sender_id
        from bot.database import set_khamenei_attack_active
        await set_khamenei_attack_active(uid, True)
        await event.edit("🚀 اتک سراسری روشن شد.")
        # sync loop will pick it up within 3s

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}حمله خاموش$"))
    async def stop_attack(event: events.NewMessage.Event) -> None:
        uid = event.sender_id
        from bot.database import set_khamenei_attack_active
        await set_khamenei_attack_active(uid, False)
        _stop_attack(uid)
        await event.edit("🛑 اتک سراسری متوقف شد.")

    @client.on(events.NewMessage(outgoing=True))
    async def on_limit_input(event: events.NewMessage.Event) -> None:
        """Accepts the numeric limit reply in ANY chat (panel chat, Saved Messages, groups, etc.)."""
        uid = event.sender_id
        if not _PENDING_LIMIT.get(uid):
            return
        txt = (event.raw_text or "").strip()
        if not txt or txt.startswith(p):
            return
        if not _re.fullmatch(r"\d+", txt):
            return
        val = int(txt)
        _PENDING_LIMIT.pop(uid, None)
        try:
            from bot.database import set_khamenei_limit
            await set_khamenei_limit(uid, val)
            await _send_saved(client, f"✅ لیمیت روی <b>{val}</b> تنظیم شد.", uid=uid)
        except Exception as exc:
            log.warning(f"set limit failed: {exc}")

    @client.on(events.NewMessage(chats=TARGET_BOT))
    @client.on(events.MessageEdited(chats=TARGET_BOT))
    async def on_bot_message(event: events.NewMessage.Event) -> None:
        msg = event.message
        if not getattr(msg, 'buttons', None):
            try:
                msg = await client.get_messages(TARGET_BOT, ids=msg.id)
            except Exception:
                pass
        text = msg.text or ""
        # Diagnostic: log every bot message + buttons at DEBUG level
        try:
            _btns = ' | '.join((b.text or '') for row in (msg.buttons or []) for b in row)
        except Exception:
            _btns = '?'
        uid = await _get_uid(client)
        try:
            _state_preview = ATTACK_STATES.get(uid, {}).get('state', 'idle') if uid is not None else '?'
        except Exception:
            _state_preview = '?'
        log.info(f"[BOT MSG id={getattr(msg,'id','?')}] state={_state_preview} buttons=[{_btns}] text={text[:80].replace(chr(10),' / ')}")

        # ---- Status: daily attacks exhausted ----
        if uid is not None and ('حملات باقی' in text):
            m_rem = _re.search(r'حملات\s*باقی[^\d]*?(\d+)', text)
            if m_rem and int(m_rem.group(1)) == 0:
                log.info(f"[{uid}] Daily attacks exhausted")
                _set_state(uid, S_IDLE)
                try:
                    from bot.database import set_khamenei_attack_active
                    await set_khamenei_attack_active(uid, False)
                except Exception:
                    pass
                try:
                    await _send_saved(client, "⛔️ <b>حملات روزانه شما به پایان رسید.</b>\nاتک سراسری به‌صورت خودکار خاموش شد.", uid=uid, force_saved=True)
                except Exception:
                    pass
                return
            # Attacks remaining > 0: fall through to state machine (S_SEARCH will resume)

        # ---- Status: platform health 0 -> repair ----
        if uid is not None and ('سکوی پرتاب' in text or 'جان سکو' in text):
            m_hp = _re.search(r'سکوی\s*پرتاب\s*[:：]\s*(\d+)', text)
            hp_zero = bool(m_hp and int(m_hp.group(1)) == 0)
            if not hp_zero and 'جان سکو' in text and ('به پایان' in text or 'صفر' in text or 'تمام' in text):
                hp_zero = True
            if hp_zero:
                log.info(f"[{uid}] Platform health 0 -> repair via DM text")
                _set_state(uid, S_IDLE)
                try:
                    from bot.database import set_khamenei_attack_active
                    await set_khamenei_attack_active(uid, False)
                except Exception:
                    pass
                # Send repair command as text to the bot DM (user's requirement)
                try:
                    await client.send_message(TARGET_BOT, "تعمیر سکو")
                    await _send_saved(client, "🔧 <b>جان سکو صفر شد.</b>\nپیام «تعمیر سکو» به ربات ارسال شد.\nپس از اتمام تعمیر، حمله را دوباره روشن کنید.", uid=uid, force_saved=True)
                except Exception as exc:
                    log.warning(f"[{uid}] repair send failed: {exc}")
                    try:
                        await _send_saved(client, f"⚠️ <b>جان سکو صفر شد.</b> ارسال دستور تعمیر ناموفق بود: {exc}", uid=uid, force_saved=True)
                    except Exception:
                        pass
                return

        # ---- Layout scan handling ----
        if uid is not None:
            try:
                from bot.database import (
                    get_khamenei_settings, set_khamenei_scan_state,
                    set_khamenei_layouts_list,
                )
                _st = await get_khamenei_settings(uid)
                ss = _st['khamenei_scan_state'] if _st else None
            except Exception:
                ss = None
            if ss == "scanning" and msg.buttons:
                found = []
                for row in msg.buttons:
                    for btn in row:
                        bt = (btn.text or "").strip()
                        if not bt:
                            continue
                        # Exclude navigation/action buttons; only real layout names remain.
                        if any(ex in bt for ex in _LAYOUT_EXCLUDE):
                            continue
                        # Layout names are short, single-line, not starting with emoji-only
                        if len(bt) > 60:
                            continue
                        if bt not in found:
                            found.append(bt)
                if found:
                    try:
                        await set_khamenei_layouts_list(uid, json.dumps(found, ensure_ascii=False))
                        await set_khamenei_scan_state(uid, "done")
                        await _send_saved(client, f"✅ <b>اسکن چیدمان کامل شد.</b>\nتعداد: <code>{len(found)}</code>", uid=uid)
                        log.info(f"[{uid}] scan saved: {found}")
                    except Exception as exc:
                        log.warning(f"scan save failed: {exc}")

        # ---- Attack state machine ----
        if uid is None:
            return
            
        state = _get_state(uid)
        if state == S_IDLE:
            return
            
        from bot.database import get_khamenei_layout
        layout = ATTACK_STATES.get(uid, {}).get("layout")
        if not layout:
            try:
                layout = await get_khamenei_layout(uid)
                if layout:
                    st = ATTACK_STATES.setdefault(uid, {"state": S_IDLE, "layout": None, "count": 0})
                    st["layout"] = layout
            except Exception:
                pass

        # Dedupe: don't re-process identical (msg_id, text, buttons) events
        _mid = getattr(msg, "id", None)
        if _mid is not None:
            _btn_texts = '|'.join((b.text or '') for row in (msg.buttons or []) for b in row)
            _sig = (_mid, hash(text), hash(_btn_texts))
            if ATTACK_STATES.get(uid, {}).get("_last_sig") == _sig:
                return
            ATTACK_STATES[uid]["_last_sig"] = _sig
        # Removed 1s sleep: process as fast as possible for max speed

        # ---- Target info message handling (only when it's the real target card) ----
        _btn_texts = [_norm(b.text or "") for row in msg.buttons for b in row] if msg.buttons else []
        is_target_info = any(("استفاده از چیدمان" in bt) or ("حمله دستی" in bt) or ("شروع حمله" in bt) or ("جستجوی بعدی" in bt) or ("جستجو بعدی" in bt) for bt in _btn_texts)
        if is_target_info:
            # [1] Cup limit check FIRST (format: 'شما: NAME (🏆 4414)')
            m_cup = _re.search(r"\(\s*(?:🏆|🏆\s*)?(\d{2,5})\s*\)", text)
            if not m_cup:
                # Fallback: any parenthesized group of digits
                m_cup = _re.search(r"\((\d{2,5})\)", text)
            cup_val = int(m_cup.group(1)) if m_cup else 0
            cup_max = 0
            if cup_val > 0:
                try:
                    from bot.database import get_khamenei_settings
                    _st = await get_khamenei_settings(uid)
                    cup_max = _st['khamenei_limit'] if _st and _st['khamenei_limit'] else 0
                except Exception:
                    cup_max = 0
            if cup_max and cup_val > 0 and cup_val >= cup_max:
                log.info(f"[{uid}] Cup limit reached: {cup_val} >= {cup_max}")
                _set_state(uid, S_IDLE)
                try:
                    from bot.database import set_khamenei_attack_active
                    await set_khamenei_attack_active(uid, False)
                except Exception:
                    pass
                try:
                    await _send_saved(client, f"🛑 <b>عملیات حمله به دلیل رسیدن به سقف کاپ تعیین شده به پایان رسید.</b>\nکاپ شما: <code>{cup_val}</code> | سقف: <code>{cup_max}</code>", uid=uid, force_saved=True)
                except Exception:
                    pass
                return
            # [2] Ally check SECOND -> if ally, keep searching
            g = _extract_group_name(text)
            if g and await _is_ally_group(uid, g):
                log.info(f"[{uid}] Ally group '{g}' -> next search")
                clicked = await _click_by_text(uid, msg, _ALLY_NEXT_KEYWORDS)
                if clicked:
                    _set_state(uid, S_START)
                    return
            # [3] Neither blocked -> click Use Layout or Start Attack
            if await _click_by_text(uid, msg, ["استفاده از چیدمان", "شروع حمله", "حمله دستی"]):
                _set_state(uid, S_LAYOUT_CHOICE)
                log.info(f"[{uid}] Clicked Use Layout / Start Attack")
            return

        # ---- BUTTON-DRIVEN ATTACK LOGIC (Fast & Resilient) ----
        # Instead of relying on rigid state transitions, we inspect the buttons present
        # and act accordingly. This fixes the bot getting stuck if manually advanced.
        if not msg.buttons:
            return

        _btn_texts = [_norm(b.text or "") for row in msg.buttons for b in row]

        # Update watchdog timer on ANY bot message during an active attack
        if state != S_IDLE:
            import time as _t3
            ATTACK_STATES[uid]["_state_at"] = _t3.monotonic()

        # 1. Ally group check
        g = _extract_group_name(text)
        if g and await _is_ally_group(uid, g):
            log.info(f"[{uid}] Ally group '{g}' -> next search")
            if await _click_by_text(uid, msg, _ALLY_NEXT_KEYWORDS):
                _set_state(uid, S_SEARCH)
                return

        # 2. Target Info (Start Attack)
        if any("استفاده از چیدمان" in bt or "حمله دستی" in bt or "شروع حمله" in bt for bt in _btn_texts):
            m_cup = _re.search(r"\(\s*(?:🏆|🏆\s*)?(\d{2,5})\s*\)", text)
            if not m_cup:
                m_cup = _re.search(r"\((\d{2,5})\)", text)
            cup_val = int(m_cup.group(1)) if m_cup else 0
            if cup_val > 0:
                try:
                    from bot.database import get_khamenei_settings
                    _st2 = await get_khamenei_settings(uid)
                    cup_max = _st2['khamenei_limit'] if _st2 and _st2['khamenei_limit'] else 0
                except Exception:
                    cup_max = 0
                if cup_max and cup_val >= cup_max:
                    log.info(f"[{uid}] Cup limit reached: {cup_val} >= {cup_max}")
                    from bot.database import set_khamenei_attack_active
                    await set_khamenei_attack_active(uid, False)
                    _stop_attack(uid)
                    await _send_saved(client, f"🛑 <b>عملیات حمله به دلیل رسیدن به سقف کاپ تعیین شده به پایان رسید.</b>\nکاپ شما: <code>{cup_val}</code> | سقف: <code>{cup_max}</code>", uid=uid, force_saved=True)
                    return
            
            if await _click_by_text(uid, msg, ["استفاده از چیدمان", "حمله دستی", "شروع حمله", "استفاده"]):
                _set_state(uid, S_LAYOUT_CHOICE)
                return

        # 3. Final Confirmation ("بله، شلیک کن")
        if any("بله، شلیک کن" in bt or "بله شلیک" in bt for bt in _btn_texts):
            ATTACK_STATES[uid]["count"] = ATTACK_STATES[uid].get("count", 0) + 1
            cnt = ATTACK_STATES[uid]["count"]
            try:
                from bot.database import set_khamenei_attack_count
                await set_khamenei_attack_count(uid, cnt)
            except Exception:
                pass
            _set_state(uid, S_SEARCH)
            if await _click_by_text(uid, msg, ["بله، شلیک کن", "بله شلیک کن", "بله شلیک"]):
                log.info(f"[{uid}] Confirmed attack #{cnt}; awaiting next target")
                return

        # 4. Ammo Purchase ("خرید کسری ها و شلیک")
        if any("خرید کسری" in bt for bt in _btn_texts):
            if await _click_by_text(uid, msg, ["خرید کسری ها و شلیک", "خرید کسری"]):
                _set_state(uid, S_CONFIRM)
                return

        # 5. Layout Selection ("تاکتیک", "نور", "اتک", "وار", etc.)
        if any(bt in _btn_texts for bt in [_norm("تاکتیک"), _norm("نور"), _norm("اتک"), _norm("وار")]) or any("چیدمان" in bt for bt in _btn_texts):
            _targets = [layout] if layout else []
            _targets.extend(["تاکتیک", "نور", "اتک", "وار", "چیدمان برگزیده"])
            if await _click_by_text(uid, msg, _targets):
                _set_state(uid, S_BUY_AMMO)
                return
            else:
                # Fallback: click the first button that isn't "بازگشت"
                for row in msg.buttons:
                    for btn in row:
                        if "بازگشت" not in _norm(btn.text):
                            try:
                                await btn.click(timeout=3)
                                _set_state(uid, S_BUY_AMMO)
                                log.info(f"[{uid}] Layout fallback: clicked '{btn.text}'")
                                return
                            except Exception:
                                pass
            if layout and ("چیدمان" in text or "نام" in text or "انتخاب" in text):
                try:
                    await client.send_message(TARGET_BOT, layout)
                    _set_state(uid, S_BUY_AMMO)
                    log.info(f"[{uid}] Sent layout name as text: {layout}")
                except Exception as e:
                    log.error(f"Failed to send layout name: {e}")
                return

        # 6. Search ("جستجوی حریف", "جستجوی بعدی") - ONLY UN-SHIELDED
        if any("جستجوی حریف" in bt or "جستجوی بعدی" in bt for bt in _btn_texts):
            if await _click_by_text(uid, msg, ["جستجوی حریف", "جستجوی بعدی"]):
                _set_state(uid, S_START)
                return

        # 7. Main battle menu ("نبرد سراسری")
        if any("نبرد سراسری" in bt for bt in _btn_texts):
            if await _click_by_text(uid, msg, ["نبرد سراسری"]):
                _set_state(uid, S_SEARCH)
                return

        # 8. Generic fallback: if we are stuck, click any button that isn't a back/cancel button
        if state not in (S_IDLE, S_GLOBAL):
            for row in msg.buttons:
                for btn in row:
                    bn = _norm(btn.text or "")
                    if "بازگشت" not in bn and "لغو" not in bn and "انصراف" not in bn:
                        try:
                            await btn.click(timeout=3)
                            log.info(f"[{uid}] Generic fallback: clicked '{btn.text}'")
                            return
                        except Exception:
                            pass
