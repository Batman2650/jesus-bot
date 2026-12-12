"""Stalk & Security plugin (استاک).

Behaviour:
- `.استاک` in any chat OTHER than Saved Messages  → delete the command and reply
  "برای استاک به سیو مسیج خود مراجعه کنید" (same chat).
- `.استاک` in Saved Messages                       → prompt for target ID/username.
- Next message in Saved Messages (the target)      → query via the ADMIN account
  (fast path) and deliver the result to Saved Messages.

Why we insist on Saved Messages: the target prompt/response contains personal
info; keeping it out of random group chats avoids leaks and prevents the
"next outgoing message in a group" from being mistaken for the target.
"""
import asyncio
import os
import re
import logging
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.osint")
TARGET_BOT = "@funstatloper_bot"
USER_STATES = {}

# Read admin id from env directly so this plugin also works on selfonly hosts.
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")


def _clean(txt: str) -> str:
    return re.sub(r"\s+", " ", txt or "").strip()


def _is_noise(clean: str) -> bool:
    low = clean.lower()
    if len(clean) < 30:
        return True
    for k in ("searching", "looking", "loading", "please wait", "wait a",
              "⏳", "در حال جستجو", "صبر کنید", "لطفا صبر"):
        if k in low:
            return True
    return False


async def _run_osint(query_client, target: str) -> str | None:
    """Ask @funstatloper_bot via query_client; return cleaned answer or None.

    Fast path: single attempt, 20s hard deadline, 4s per message. Most answers
    arrive in < 4 seconds.
    """
    try:
        async with query_client.conversation(TARGET_BOT, timeout=20) as conv:
            sent = await conv.send_message(target)
            try:
                await sent.delete()
            except Exception:
                pass
            deadline = asyncio.get_event_loop().time() + 18
            last = ""
            while asyncio.get_event_loop().time() < deadline:
                try:
                    resp = await asyncio.wait_for(conv.get_response(), timeout=4)
                except asyncio.TimeoutError:
                    break
                txt = resp.text or ""
                if not txt:
                    try:
                        await resp.delete()
                    except Exception:
                        pass
                    continue
                clean = _clean(txt)
                # Do not delete yet — if this was the answer, we want its text.
                if _is_noise(clean):
                    last = clean
                    try:
                        await resp.delete()
                    except Exception:
                        pass
                    continue
                # Non-noise answer found → keep the message, return text.
                return clean
            if last and len(last) >= 10:
                return last
    except Exception as e:
        log.warning(f"OSINT failed on {target}: {type(e).__name__} - {e}")
    return None


async def _resolve_query_client(requesting_client):
    """Return a client that can actually talk to funstat.

    Priority: admin client (if available on THIS host) → requesting client.
    funstat is a public bot, so using the requester's own account as a fallback
    is safe. This is what fixes multi-host setups where the admin selfbot runs
    on a different replica (host B has no ACTIVE_CLIENTS[ADMIN_ID]).
    """
    try:
        from selfbot.manager import ACTIVE_CLIENTS
        admin_client = ACTIVE_CLIENTS.get(ADMIN_ID)
        if admin_client is not None and admin_client.is_connected():
            return admin_client
    except Exception as e:
        log.warning(f"admin lookup failed: {e}")
    # Fallback: the requester's own client (same account that ran .استاک)
    try:
        if requesting_client and requesting_client.is_connected():
            return requesting_client
    except Exception:
        pass
    return None


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX
    me_cache = {"id": None}

    async def _me_id():
        if me_cache["id"] is None:
            try:
                m = await client.get_me()
                me_cache["id"] = m.id
            except Exception:
                pass
        return me_cache["id"]

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}استاک$"))
    async def osint_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if not uid:
            return
        # If the command is NOT in Saved Messages → redirect.
        if event.chat_id != uid:
            try:
                await event.delete()
            except Exception:
                pass
            try:
                await client.send_message(
                    event.chat_id,
                    "🔍 برای استاک به سیو مسیج خود مراجعه کنید.",
                )
            except Exception as e:
                log.warning(f"redirect failed: {e}")
            return
        # In Saved Messages → start the flow by editing the command itself.
        USER_STATES[uid] = "WAITING_TARGET"
        try:
            await event.edit(
                "🛡 <b>بخش استاک</b>\n\n"
                "آیدی عددی یا یوزرنیم هدف را بفرست:\n"
                f"برای انصراف: <code>{p}انصراف</code>",
                parse_mode="html",
            )
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}انصراف$"))
    async def cancel_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if not uid:
            return
        USER_STATES.pop(uid, None)
        try:
            await event.edit("❌ عملیات لغو شد.")
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True))
    async def process_target(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if not uid:
            return
        if USER_STATES.get(uid) != "WAITING_TARGET":
            return
        # Only accept the target in Saved Messages — never in random chats.
        if event.chat_id != uid:
            return
        text = (event.raw_text or "").strip()
        if not text or text.startswith(p):
            return
        USER_STATES.pop(uid, None)
        await event.edit(f"⏳ در حال استعلام <code>{text}</code>...", parse_mode="html")

        query_client = await _resolve_query_client(client)
        if query_client is None:
            await event.edit("❌ هیچ اکانت متصلی برای استعلام موجود نیست.")
            return

        try:
            result = await _run_osint(query_client, text)
        except Exception as e:
            result = None
            log.warning(f"osint crashed: {e}")

        if result:
            body = f"🔍 <b>استاک <code>{text}</code></b>\n\n{result}\n\n✨ <b>Jesus Self</b>"
        else:
            body = (
                f"❌ استعلام <code>{text}</code> نتیجه نداد.\n\n"
                "دوباره تلاش کن یا آیدی/یوزرنیم را چک کن."
            )
        # Deliver the result to Saved Messages (edit the placeholder).
        try:
            await event.edit(body, parse_mode="html")
            return
        except Exception:
            pass
        try:
            await client.send_message("me", body, parse_mode="html", link_preview=False)
        except Exception as e:
            log.warning(f"osint deliver failed: {e}")
