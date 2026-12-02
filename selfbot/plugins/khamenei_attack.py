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
_ATTACK_STUCK_SECONDS = 180
_SCAN_TIMEOUT_SECONDS = 90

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
    "استفاده از چیدمان", "خرید", "شلیک", "بله", "خیر", "تایید", "تأیید",
    "جستجو", "جستجوی", "شروع حمله", "منو", "لغو", "انصراف", "جستجوگر",
)
_ALLY_NEXT_KEYWORDS = ("جستجوی بعدی", "جستجو بعدی", "بعدی", "رد کردن", "skip")


def _norm(text: str) -> str:
    v = str(text or "").casefold().replace("ي", "ی").replace("ك", "ک")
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


async def _click_by_text(message, texts):
    """Clicks the first button whose normalized text contains any of the targets (also normalized)."""
    if not message.buttons:
        return False
    for row in message.buttons:
        for btn in row:
            raw = btn.text or ""
            btn_norm = _norm(raw)
            if not btn_norm:
                continue
            for target in texts:
                if _norm(target) in btn_norm:
                    try:
                        await btn.click()
                        log.info(f"Clicked '{raw}' (matched '{target}')")
                        return True
                    except Exception as e:
                        log.warning(f"Click failed on '{raw}': {e}")
    return False


async def _click_advance(message, texts, uid, new_state):
    """Click a button and set state BEFORE clicking to avoid race with bot replies."""
    if not message.buttons:
        return False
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
                        await btn.click()
                        log.info(f"[{uid}] Clicked '{raw}' -> {new_state}")
                        return True
                    except Exception as e:
                        log.warning(f"[{uid}] Click failed on '{raw}': {e}")
                        # revert will be handled by caller if needed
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
            await asyncio.sleep(0.4)
        except asyncio.CancelledError:
            break
        try:
            me = await client.get_me()
            uid = me.id
        except Exception:
            continue
        try:
            from bot.database import (
                get_khamenei_attack_active, set_khamenei_attack_active,
                get_khamenei_limit_prompt, set_khamenei_limit_prompt,
                get_khamenei_scan_state, set_khamenei_scan_state,
            )
            active = await get_khamenei_attack_active(uid)
            cur = _get_state(uid)
            if active and cur == S_IDLE:
                await _start_attack(client, uid)
            elif (not active) and cur != S_IDLE:
                _stop_attack(uid)

            # limit prompt (fires immediately into the user's panel chat)
            lp = await get_khamenei_limit_prompt(uid)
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
            ss = await get_khamenei_scan_state(uid)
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

            # Stuck-attack watchdog
            cur2 = _get_state(uid)
            if cur2 != S_IDLE:
                import time as _t2
                st = ATTACK_STATES.get(uid, {})
                state_at = st.get("_state_at", 0)
                if state_at and (_t2.monotonic() - state_at) > _ATTACK_STUCK_SECONDS:
                    log.warning(f"[{uid}] attack stuck in {cur2} > {_ATTACK_STUCK_SECONDS}s; stopping")
                    _stop_attack(uid)
                    try:
                        await set_khamenei_attack_active(uid, False)
                    except Exception:
                        pass
                    try:
                        await _send_saved(client, f"⚠️ اتک سراسری به‌دلیل عدم پاسخ ربات متوقف شد (مرحله: {cur2}).", uid=uid)
                    except Exception:
                        pass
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
        text = msg.text or ""
        # Diagnostic: log every bot message + buttons at DEBUG level
        try:
            _btns = ' | '.join((b.text or '') for row in (msg.buttons or []) for b in row)
        except Exception:
            _btns = '?'
        try:
            _state_preview = ATTACK_STATES.get((await client.get_me()).id, {}).get('state', 'idle')
        except Exception:
            _state_preview = '?'
        log.info(f"[BOT MSG id={getattr(msg,'id','?')}] state={_state_preview} buttons=[{_btns}] text={text[:80].replace(chr(10),' / ')}")

        # Resolve uid: try to find the active uid in ATTACK_STATES.
        try:
            me = await client.get_me()
            uid = me.id
        except Exception:
            uid = None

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
                    get_khamenei_scan_state, set_khamenei_scan_state,
                    set_khamenei_layouts_list,
                )
                ss = await get_khamenei_scan_state(uid)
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
        layout = ATTACK_STATES[uid].get("layout")

        # Dedupe: don't re-process identical (msg_id, text, buttons) events
        _mid = getattr(msg, "id", None)
        if _mid is not None:
            _btn_texts = '|'.join((b.text or '') for row in (msg.buttons or []) for b in row)
            _sig = (_mid, hash(text), hash(_btn_texts))
            if ATTACK_STATES.get(uid, {}).get("_last_sig") == _sig:
                return
            ATTACK_STATES[uid]["_last_sig"] = _sig
        # Removed 1s sleep: process as fast as possible for max speed

        # ---- Target info message handling (only when it's the target card) ----
        is_target_info = ('هدف شناسایی شد' in text) or ('در گروه:' in text)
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
                    from bot.database import get_khamenei_limit
                    cup_max = await get_khamenei_limit(uid)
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
                clicked = await _click_by_text(msg, _ALLY_NEXT_KEYWORDS)
                if clicked:
                    _set_state(uid, S_START)
                    return
            # [3] Neither blocked -> click شروع حمله
            if await _click_by_text(msg, ["شروع حمله"]):
                _set_state(uid, S_LAYOUT_CHOICE)
                log.info(f"[{uid}] Clicked Start Attack")
            return

        if state == S_GLOBAL:
            await _click_advance(msg, ["نبرد سراسری", "سراسری"], uid, S_SEARCH)

        elif state == S_SEARCH:
            # Accept both initial search and next search
            await _click_advance(msg, ["جستجوی حریف", "جستجوی بعدی", "جستجو"], uid, S_START)

        elif state == S_START:
            # Target info handled above; other messages: nothing
            pass

        elif state == S_LAYOUT_CHOICE:
            await _click_advance(msg, ["استفاده از چیدمان"], uid, S_LAYOUT_NAME)

        elif state == S_LAYOUT_NAME:
            # Click exact layout name button (fast path)
            if layout:
                clicked = await _click_advance(msg, [layout], uid, S_BUY_AMMO)
                if not clicked and ("چیدمان" in text or "نام" in text):
                    try:
                        await client.send_message(TARGET_BOT, layout)
                        _set_state(uid, S_BUY_AMMO)
                        log.info(f"[{uid}] Sent layout name as text: {layout}")
                    except Exception as e:
                        log.error(f"Failed to send layout name: {e}")

        elif state == S_BUY_AMMO:
            clicked = await _click_advance(msg, ["خرید کسری و شلیک", "خرید کسری"], uid, S_CONFIRM)
            if not clicked:
                await _click_advance(msg, ["بله، پاکسازی هوشمند و شلیک", "پاکسازی هوشمند", "بله"], uid, S_CONFIRM)

        elif state == S_CONFIRM:
            # Final confirmation: click بله/تایید and immediately restart loop
            if msg.buttons:
                for row in msg.buttons:
                    for btn in row:
                        raw = btn.text or ""
                        bn = _norm(raw)
                        if not bn:
                            continue
                        if any(_norm(t) in bn for t in ["بله شلیک کن", "بله شلیک", "تایید", "بله"]):
                            # increment count and set state BEFORE click
                            ATTACK_STATES[uid]["count"] = ATTACK_STATES[uid].get("count", 0) + 1
                            cnt = ATTACK_STATES[uid]["count"]
                            try:
                                from bot.database import set_khamenei_attack_count
                                await set_khamenei_attack_count(uid, cnt)
                            except Exception:
                                pass
                            _set_state(uid, S_SEARCH)
                            try:
                                await btn.click()
                                log.info(f"[{uid}] Confirmed attack #{cnt}; awaiting next target")
                            except Exception as e:
                                log.warning(f"[{uid}] confirm click failed: {e}")
                            return
