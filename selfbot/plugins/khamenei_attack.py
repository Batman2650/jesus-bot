"""Khamenei attack plugin: automated attacks on @seyed_ali_khamenei_bot."""
import asyncio
import logging
from telethon import events
from telethon.tl.custom import Message
from selfbot.config import config

log = logging.getLogger("selfbot.khamenei")

TARGET_BOT = "seyed_ali_khamenei_bot"

# State tracker per user_id: { user_id: {"state": str, "layout": str} }
ATTACK_STATES = {}

# States
S_IDLE = "idle"
S_GLOBAL = "waiting_global"
S_SEARCH = "waiting_search"
S_START = "waiting_start"
S_LAYOUT_CHOICE = "waiting_layout_choice"
S_LAYOUT_NAME = "waiting_layout_name"
S_BUY_AMMO = "waiting_buy_ammo"
S_CONFIRM = "waiting_confirm"

def _get_state(uid):
    return ATTACK_STATES.get(uid, {}).get("state", S_IDLE)

def _set_state(uid, state, layout=None):
    st = ATTACK_STATES.setdefault(uid, {"state": S_IDLE, "layout": None})
    st["state"] = state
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

def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}حمله سراسری$"))
    async def start_attack(event: events.NewMessage.Event) -> None:
        uid = event.sender_id
        from bot.database import get_khamenei_layout
        layout = await get_khamenei_layout(uid)
        if not layout:
            await event.edit("⚠️ لطفاً ابتدا چیدمان خود را در پنل تنظیم کنید.")
            return
        _set_state(uid, S_GLOBAL, layout)
        await event.edit("🚀 در حال ارسال دستور حمله به ربات...")
        try:
            await client.send_message(TARGET_BOT, "حمله")
        except Exception as e:
            log.exception("Failed to send attack command: %s", e)
            await event.edit(f"❌ خطا در ارسال دستور: {e}")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}حمله خاموش$"))
    async def stop_attack(event: events.NewMessage.Event) -> None:
        uid = event.sender_id
        ATTACK_STATES.pop(uid, None)
        await event.edit("🛑 حمله متوقف شد.")

    @client.on(events.NewMessage(chats=TARGET_BOT))
    @client.on(events.MessageEdited(chats=TARGET_BOT))
    async def on_bot_message(event: events.NewMessage.Event) -> None:
        # Only react if we are in an attack for the admin (or any user).
        # Since this is a selfbot, the message is incoming from the bot.
        # We need to find which of our users is active.
        active_uids = [uid for uid, data in ATTACK_STATES.items() if data["state"] != S_IDLE]
        if not active_uids:
            return
        
        # Assuming single active attack for now (admin)
        uid = active_uids[0]
        state = _get_state(uid)
        layout = ATTACK_STATES[uid].get("layout")
        msg = event.message
        text = msg.text or ""
        
        # Avoid infinite loop: add a small delay to let the bot update
        await asyncio.sleep(1)

        if state == S_GLOBAL:
            if await _click_by_text(msg, ["نبرد سراسری", "نبرد سراسری"]):
                _set_state(uid, S_SEARCH)
                log.info(f"[{uid}] Clicked Global Battle")

        elif state == S_SEARCH:
            if await _click_by_text(msg, ["جستجوی حریف", "جستجوی حریف"]):
                _set_state(uid, S_START)
                log.info(f"[{uid}] Clicked Search Opponent")

        elif state == S_START:
            if await _click_by_text(msg, ["شروع حمله", "شروع حمله"]):
                _set_state(uid, S_LAYOUT_CHOICE)
                log.info(f"[{uid}] Clicked Start Attack")

        elif state == S_LAYOUT_CHOICE:
            if await _click_by_text(msg, ["استفاده از چیدمان", "استفاده از چیدمان"]):
                _set_state(uid, S_LAYOUT_NAME)
                log.info(f"[{uid}] Clicked Use Layout")

        elif state == S_LAYOUT_NAME:
            # First try to click a button with the layout name
            if layout and await _click_by_text(msg, [layout]):
                _set_state(uid, S_BUY_AMMO)
                log.info(f"[{uid}] Clicked layout button: {layout}")
            else:
                # If no button, maybe it's a text prompt, so we send the layout name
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
                _set_state(uid, S_IDLE)
                ATTACK_STATES[uid]["state"] = S_IDLE

