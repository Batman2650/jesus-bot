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
    "بازگشت", "استفاده از چیدمان", "خرید", "شلیک", "بله", "خیر",
    "تایید", "تأیید", "جستجو", "جستجوی", "شروع حمله", "منو",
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
    """Clicks the first button whose text matches any of the provided strings (case-insensitive substring)."""
    if not message.buttons:
        return False
    for row in message.buttons:
        for btn in row:
            btn_text = btn.text.strip()
            for target in texts:
                if target in btn_text:
                    try:
                        await btn.click()
                        return True
                    except Exception as e:
                        log.warning(f"Click failed on '{btn_text}': {e}")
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


async def _send_saved(client, text, uid=None):
    """Send a notification to the chat where the user opened .پنل (fallback: Saved Messages)."""
    target = None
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


async def _sync_loop(client):
    """Polls DB every 3s for attack-active / limit-prompt / scan-request flags."""
    while True:
        try:
            await asyncio.sleep(3)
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

            # limit prompt
            lp = await get_khamenei_limit_prompt(uid)
            if lp:
                await set_khamenei_limit_prompt(uid, 0)
                _PENDING_LIMIT[uid] = True
                await _send_saved(client, "🚦 لطفا کاپ توقف حملات را وارد کنید", uid=uid)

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

        # Resolve uid: try to find the active uid in ATTACK_STATES.
        try:
            me = await client.get_me()
            uid = me.id
        except Exception:
            uid = None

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
                        if any(ex in bt for ex in _LAYOUT_EXCLUDE):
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

        # Dedupe: don't re-process identical (msg_id, text) events
        _mid = getattr(msg, "id", None)
        if _mid is not None:
            _sig = (_mid, hash(text))
            if ATTACK_STATES.get(uid, {}).get("_last_sig") == _sig:
                return
            ATTACK_STATES[uid]["_last_sig"] = _sig

        await asyncio.sleep(1)

        # Ally skip: check target message for group name in ANY relevant state
        g = _extract_group_name(text)
        if g and await _is_ally_group(uid, g):
            log.info(f"[{uid}] Ally group detected '{g}' -> skip")
            clicked = await _click_by_text(msg, _ALLY_NEXT_KEYWORDS)
            if clicked:
                _set_state(uid, S_SEARCH)
                return

        if state == S_GLOBAL:
            if await _click_by_text(msg, ["نبرد سراسری"]):
                _set_state(uid, S_SEARCH)
                log.info(f"[{uid}] Clicked Global Battle")

        elif state == S_SEARCH:
            if await _click_by_text(msg, ["جستجوی حریف"]):
                _set_state(uid, S_START)
                log.info(f"[{uid}] Clicked Search Opponent")

        elif state == S_START:
            if await _click_by_text(msg, ["شروع حمله"]):
                _set_state(uid, S_LAYOUT_CHOICE)
                log.info(f"[{uid}] Clicked Start Attack")

        elif state == S_LAYOUT_CHOICE:
            if await _click_by_text(msg, ["استفاده از چیدمان"]):
                _set_state(uid, S_LAYOUT_NAME)
                log.info(f"[{uid}] Clicked Use Layout")

        elif state == S_LAYOUT_NAME:
            if layout and await _click_by_text(msg, [layout]):
                _set_state(uid, S_BUY_AMMO)
                log.info(f"[{uid}] Clicked layout button: {layout}")
            else:
                if "چیدمان" in text or "نام" in text:
                    try:
                        await client.send_message(TARGET_BOT, layout)
                        _set_state(uid, S_BUY_AMMO)
                        log.info(f"[{uid}] Sent layout name: {layout}")
                    except Exception as e:
                        log.error(f"Failed to send layout name: {e}")

        elif state == S_BUY_AMMO:
            if await _click_by_text(msg, ["خرید کسری و شلیک", "خرید کسری"]):
                _set_state(uid, S_CONFIRM)
                log.info(f"[{uid}] Clicked Buy Ammo & Shoot")
            elif await _click_by_text(msg, ["بله، پاکسازی هوشمند و شلیک", "بله"]):
                _set_state(uid, S_CONFIRM)
                log.info(f"[{uid}] Clicked Smart Cleanup & Shoot")

        elif state == S_CONFIRM:
            if await _click_by_text(msg, ["بله شلیک کن", "بله شلیک", "تایید"]):
                log.info(f"[{uid}] Clicked Final Confirmation")
                ATTACK_STATES[uid]["count"] = ATTACK_STATES[uid].get("count", 0) + 1
                cnt = ATTACK_STATES[uid]["count"]
                # check limit (persisted to DB for restart-safety)
                try:
                    from bot.database import get_khamenei_limit, set_khamenei_attack_active, set_khamenei_attack_count
                    limit = await get_khamenei_limit(uid)
                    try:
                        await set_khamenei_attack_count(uid, cnt)
                    except Exception:
                        pass
                except Exception:
                    limit = 0
                if limit and cnt >= limit:
                    log.info(f"[{uid}] Limit reached ({cnt}/{limit}); stopping")
                    _set_state(uid, S_IDLE)
                    try:
                        await set_khamenei_attack_active(uid, False)
                    except Exception:
                        pass
                    await _send_saved(client, f"🛑 <b>لیمیت ({limit}) رسید.</b> اتک سراسری متوقف شد.", uid=uid)
                else:
                    # continue: go back to search
                    _set_state(uid, S_SEARCH)
                    try:
                        await _click_by_text(msg, ["جستجوی حریف", "جستجو"])
                    except Exception:
                        pass
