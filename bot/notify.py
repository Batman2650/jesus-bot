"""Notification router: sends messages to the chat where the user ran `.پنل`.

Falls back to Saved Messages when no panel chat was recorded.
"""
import logging

log = logging.getLogger("bot.notify")


async def get_target(client, user_id=None):
    """Resolve target chat id for notifications."""
    uid = user_id
    if uid is None:
        try:
            me = await client.get_me()
            uid = me.id
        except Exception:
            uid = None
    if uid is not None:
        try:
            from bot.database import get_panel_chat_id
            cid = await get_panel_chat_id(uid)
            if cid is not None:
                return cid
        except Exception as exc:
            log.warning(f"panel chat lookup failed: {exc}")
    return "me"


async def notify(client, text, user_id=None, **kwargs):
    """Send text to panel chat (or Saved Messages fallback).

    kwargs are forwarded to client.send_message (e.g. parse_mode, link_preview).
    """
    target = await get_target(client, user_id)
    kwargs.setdefault("link_preview", False)
    try:
        return await client.send_message(target, text, **kwargs)
    except Exception as exc:
        log.warning(f"notify failed to {target}: {exc}")
        if target != "me":
            try:
                return await client.send_message("me", text, **kwargs)
            except Exception as exc2:
                log.warning(f"notify fallback to Saved Messages failed: {exc2}")


async def notify_file(client, file, caption=None, user_id=None, **kwargs):
    """Send a file to panel chat (or Saved Messages fallback)."""
    target = await get_target(client, user_id)
    try:
        return await client.send_file(target, file, caption=caption, **kwargs)
    except Exception as exc:
        log.warning(f"notify_file failed to {target}: {exc}")
        if target != "me":
            try:
                return await client.send_file("me", file, caption=caption, **kwargs)
            except Exception as exc2:
                log.warning(f"notify_file fallback failed: {exc2}")
