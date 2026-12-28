"""Personalization plugin.

Features:
- Always Online: keeps the account appearing online 24/7
- Always Typing: shows "typing..." in recent groups
- Auto Seen: marks all incoming messages as read automatically

Toggles are stored in Neon per user. Background loops are resilient to
disconnects, DB hiccups, and rate limits. Tasks are stored per-client and
recreated on every new client instance (so a reconnect always starts fresh
without leaking duplicate loops).
"""
import asyncio
import logging

from telethon import events, functions
from telethon.tl.types import SendMessageTypingAction

from selfbot.config import config

log = logging.getLogger("selfbot.personalization")
SIG = "🛡 Jesus Self | شخصی‌سازی"

# Per-user running tasks (avoid duplicate loops after reconnect).
# Keyed by account user_id (stable across reconnects) instead of id(client)
# (which changes on every reconnect and would leak orphan tasks forever).
_RUNNING_TASKS = {}

# Settings to keep online as frequently as possible without triggering
# Telegram's flood-protection. 12s is a safe middle ground.
_ONLINE_REFRESH_SECONDS = 12
_TYPING_INTERVAL_SECONDS = 4
_AUTOSEEN_INTERVAL_SECONDS = 25


async def _online_loop(client, me_id):
    """Continuously send UpdateStatusRequest(offline=False)."""
    from bot.database import get_setting
    while True:
        try:
            try:
                from bot.anti_rip import is_quiet as _is_q
                if _is_q(me_id):
                    await asyncio.sleep(15)
                    continue
            except Exception:
                pass
            if not client.is_connected():
                await asyncio.sleep(5)
                continue
            try:
                enabled = await get_setting(me_id, "always_online", 0)
            except Exception as e:
                log.debug(f"[online] DB read failed: {e}")
                enabled = 0
            if enabled:
                try:
                    await client(functions.account.UpdateStatusRequest(offline=False))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.debug(f"[online] UpdateStatus failed: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"[online] loop error: {e}")
        await asyncio.sleep(_ONLINE_REFRESH_SECONDS)


async def _typing_loop(client, me_id):
    """Broadcast 'typing' to recent groups/channels when enabled."""
    from bot.database import get_setting
    while True:
        try:
            try:
                from bot.anti_rip import is_quiet as _is_q
                if _is_q(me_id):
                    await asyncio.sleep(15)
                    continue
            except Exception:
                pass
            if not client.is_connected():
                await asyncio.sleep(10)
                continue
            try:
                enabled = await get_setting(me_id, "always_typing", 0)
            except Exception:
                enabled = 0
            if enabled:
                try:
                    targets = []
                    async for dialog in client.iter_dialogs(limit=5):
                        if dialog.is_group or dialog.is_channel:
                            targets.append(dialog.id)
                    for tid in targets[:5]:
                        try:
                            await client(functions.messages.SetTypingRequest(
                                peer=tid, action=SendMessageTypingAction()
                            ))
                        except Exception as e:
                            log.debug(f"[typing] SetTyping failed on {tid}: {e}")
                        await asyncio.sleep(0.3)
                except Exception as e:
                    log.debug(f"[typing] broadcast err: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"[typing] loop error: {e}")
        await asyncio.sleep(_TYPING_INTERVAL_SECONDS)


async def _autoseen_loop(client, me_id):
    """Mark all unread messages as read every ~25s."""
    from bot.database import get_setting
    while True:
        try:
            try:
                from bot.anti_rip import is_quiet as _is_q
                if _is_q(me_id):
                    await asyncio.sleep(15)
                    continue
            except Exception:
                pass
            if not client.is_connected():
                await asyncio.sleep(15)
                continue
            try:
                enabled = await get_setting(me_id, "auto_seen", 0)
            except Exception:
                enabled = 0
            if enabled:
                try:
                    async for dialog in client.iter_dialogs(limit=30):
                        if getattr(dialog, "unread_count", 0) and dialog.unread_count > 0:
                            try:
                                await client.send_read_acknowledge(dialog.id)
                            except Exception as e:
                                log.debug(f"[autoseen] ack failed {dialog.id}: {e}")
                            await asyncio.sleep(0.4)
                except Exception as e:
                    log.debug(f"[autoseen] iter err: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"[autoseen] loop error: {e}")
        await asyncio.sleep(_AUTOSEEN_INTERVAL_SECONDS)


async def _bootstrap_loops(client):
    """Wait for the client to be ready, then start the three background loops.
    Cancels any previous tasks for this client instance to prevent duplicates."""
    import re as _re  # noqa: F401
    # wait until connected (up to ~90s)
    for _ in range(90):
        try:
            if client.is_connected():
                break
        except Exception:
            pass
        await asyncio.sleep(1)
    try:
        me = await client.get_me()
        me_id = me.id
    except Exception as e:
        log.warning(f"personalization bootstrap: cannot resolve own id: {e}")
        return
    # cancel existing tasks for this account, if any (survives client reconnects)
    old = _RUNNING_TASKS.pop(me_id, None)
    if old:
        for t in old:
            if not t.done():
                t.cancel()
    # Also drop any orphan tasks from dead clients (defensive cleanup)
    for other_uid, other_tasks in list(_RUNNING_TASKS.items()):
        if other_uid == me_id:
            continue
        if all(getattr(t, "done", lambda: True)() for t in other_tasks):
            _RUNNING_TASKS.pop(other_uid, None)
    tasks = [
        asyncio.create_task(_online_loop(client, me_id)),
        asyncio.create_task(_typing_loop(client, me_id)),
        asyncio.create_task(_autoseen_loop(client, me_id)),
    ]
    _RUNNING_TASKS[me_id] = tasks
    log.info(f"personalization: started {len(tasks)} loops for uid={me_id}")


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)
    _me = {"id": None}

    async def _own_id():
        if _me["id"] is None:
            try:
                if not client.is_connected():
                    return None
                me = await client.get_me()
                _me["id"] = me.id
            except Exception:
                pass
        return _me["id"]

    async def _toggle(col):
        uid = await _own_id()
        if not uid:
            raise RuntimeError("ابتدا اکانت خود را متصل کنید")
        from bot.database import toggle_setting
        return await toggle_setting(uid, col)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}همیشه انلاین$"))
    async def cmd_always_online(event: events.NewMessage.Event) -> None:
        try:
            new = await _toggle("always_online")
            state = "🟢 روشن" if new else "🔴 خاموش"
            await event.edit(f"✨ <b>همیشه آنلاین:</b> {state}\n\n{SIG}", parse_mode="html")
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:همیشه در حال نوشتن|همیشه درحال نوشتن)$"))
    async def cmd_always_typing(event: events.NewMessage.Event) -> None:
        try:
            new = await _toggle("always_typing")
            state = "🟢 روشن" if new else "🔴 خاموش"
            await event.edit(f"✍️ <b>همیشه در حال نوشتن:</b> {state}\n\n{SIG}", parse_mode="html")
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}خواندن خودکار$"))
    async def cmd_auto_seen(event: events.NewMessage.Event) -> None:
        try:
            new = await _toggle("auto_seen")
            state = "🟢 روشن" if new else "🔴 خاموش"
            await event.edit(f"👀 <b>خواندن خودکار:</b> {state}\n\n{SIG}", parse_mode="html")
        except Exception as e:
            await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")

    # Start the background loops
    asyncio.create_task(_bootstrap_loops(client))
