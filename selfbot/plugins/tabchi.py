"""Tabchi plugin: repeatedly send a user-provided text to a chat or all chats.

Commands (prefix from config):
- .تبچی روشن              → turn on
- .تبچی خاموش             → turn off
- .تنظیم تبچی <text>      → set the text to send
- .تنظیم زمان تبچی <m:ss> → set interval (minutes:seconds)
- .تنظیم تبچی در این چت   → target = current chat
- .تنظیم مقصد تمام چت ها  → target = all groups/channels

Data is stored in Neon per user. Loop is resilient to disconnects.
"""
import asyncio
import logging
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.tabchi")
SIG = "✍️ Jesus Self | تبچی"

_RUNNING = {}


async def _loop(client, me_id):
    from bot.database import (
        get_tabchi_active, get_tabchi_text, get_tabchi_interval, get_tabchi_target,
    )
    while True:
        try:
            if not client.is_connected():
                await asyncio.sleep(10)
                continue
            try:
                active = await get_tabchi_active(me_id)
            except Exception as e:
                log.debug(f"[tabchi] DB active read: {e}")
                active = False
            if not active:
                await asyncio.sleep(4)
                continue

            try:
                text = await get_tabchi_text(me_id)
                interval_str = await get_tabchi_interval(me_id)
                target = await get_tabchi_target(me_id)
            except Exception as e:
                log.debug(f"[tabchi] DB settings read: {e}")
                await asyncio.sleep(10)
                continue

            if not text or not interval_str or not target:
                await asyncio.sleep(10)
                continue

            try:
                parts = interval_str.strip().split(":")
                cooldown = int(parts[0]) * 60 + int(parts[1])
                if cooldown < 20:
                    cooldown = 20
            except Exception:
                cooldown = 60

            if target == "all":
                try:
                    count = 0
                    async for dialog in client.iter_dialogs(limit=30):
                        if not (dialog.is_group or dialog.is_channel):
                            continue
                        try:
                            await client.send_message(dialog.id, text)
                            count += 1
                        except Exception as e:
                            log.debug(f"[tabchi] send {dialog.id}: {e}")
                        await asyncio.sleep(1)
                    log.info(f"[tabchi] sent to {count} chats")
                except Exception as e:
                    log.debug(f"[tabchi] broadcast: {e}")
            else:
                try:
                    await client.send_message(int(target), text)
                    log.info(f"[tabchi] sent to {target}")
                except Exception as e:
                    log.debug(f"[tabchi] send: {e}")

            await asyncio.sleep(cooldown)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"[tabchi] loop: {e}")
            await asyncio.sleep(30)


async def _bootstrap(client):
    for _ in range(90):
        try:
            if client.is_connected():
                break
        except Exception:
            pass
        await asyncio.sleep(1)
    try:
        me = await client.get_me()
    except Exception as e:
        log.warning(f"tabchi bootstrap: {e}")
        return
    old = _RUNNING.pop(id(client), None)
    if old and not old.done():
        old.cancel()
    _RUNNING[id(client)] = asyncio.create_task(_loop(client, me.id))
    log.info(f"tabchi started for uid={me.id}")


def register(client) -> None:
    import re as _re
    p = config.PREFIX
    _ep = _re.escape(p)
    _me = {"id": None}

    async def _uid():
        if _me["id"] is None:
            try:
                if not client.is_connected():
                    return None
                me = await client.get_me()
                _me["id"] = me.id
            except Exception:
                pass
        return _me["id"]

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:تبچی|تنظیم تبچی|تنظیم زمان تبچی|تنظیم مقصد).*"))
    async def tabchi_cmd(event: events.NewMessage.Event) -> None:
        uid = await _uid()
        if not uid:
            return
        raw = (event.raw_text or "").strip()
        from bot.database import (
            set_tabchi_active, set_tabchi_text, set_tabchi_interval,
            set_tabchi_target, get_tabchi_text, get_tabchi_interval, get_tabchi_target,
        )

        try:
            if raw == f"{p}تبچی روشن":
                txt = await get_tabchi_text(uid)
                iv = await get_tabchi_interval(uid)
                tg = await get_tabchi_target(uid)
                if not txt:
                    await event.edit(f"⚠️ ابتدا متن را تنظیم کن: <code>{p}تنظیم تبچی &lt;متن&gt;</code>", parse_mode="html")
                    return
                if not iv:
                    await event.edit(f"⚠️ ابتدا زمان را تنظیم کن: <code>{p}تنظیم زمان تبچی 5:0</code>", parse_mode="html")
                    return
                if not tg:
                    await event.edit(f"⚠️ ابتدا مقصد را تنظیم کن: <code>{p}تنظیم تبچی در این چت</code> یا <code>{p}تنظیم مقصد تمام چت ها</code>", parse_mode="html")
                    return
                await set_tabchi_active(uid, True)
                await event.edit(f"✅ <b>تبچی روشن شد.</b>\n\n{SIG}", parse_mode="html")
                return

            if raw == f"{p}تبچی خاموش":
                await set_tabchi_active(uid, False)
                await event.edit(f"🔴 <b>تبچی خاموش شد.</b>\n\n{SIG}", parse_mode="html")
                return

            if raw == f"{p}تنظیم تبچی در این چت":
                try:
                    chat = await event.get_chat()
                    title = getattr(chat, "title", None) or getattr(chat, "username", None) or "چت"
                except Exception:
                    title = "چت"
                await set_tabchi_target(uid, str(event.chat_id), title)
                await event.edit(f"✅ <b>مقصد تبچی:</b> همین چت ({title})\n\n{SIG}", parse_mode="html")
                return

            if raw == f"{p}تنظیم مقصد تمام چت ها":
                await set_tabchi_target(uid, "all", "تمام چت ها")
                await event.edit(f"✅ <b>مقصد تبچی:</b> تمام گروه‌ها و کانال‌ها\n\n{SIG}", parse_mode="html")
                return

            if raw.startswith(f"{p}تنظیم زمان تبچی "):
                iv = raw[len(f"{p}تنظیم زمان تبچی "):].strip()
                if not _re.fullmatch(r"\d+:\d{1,2}", iv):
                    await event.edit(f"⚠️ فرمت زمان اشتباه است. مثال: <code>{p}تنظیم زمان تبچی 5:0</code> (دقیقه:ثانیه)", parse_mode="html")
                    return
                await set_tabchi_interval(uid, iv)
                await event.edit(f"✅ <b>زمان تبچی:</b> هر {iv} (دقیقه:ثانیه)\n\n{SIG}", parse_mode="html")
                return

            if raw.startswith(f"{p}تنظیم تبچی "):
                new_text = raw[len(f"{p}تنظیم تبچی "):].strip()
                if not new_text:
                    return
                if len(new_text) > 2000:
                    await event.edit("⚠️ متن خیلی طولانی است.")
                    return
                await set_tabchi_text(uid, new_text)
                preview = new_text if len(new_text) <= 60 else new_text[:60] + "..."
                await event.edit(f"✅ <b>متن تبچی تنظیم شد:</b>\n<blockquote>{preview}</blockquote>\n\n{SIG}", parse_mode="html")
                return

            await event.edit(
                f"✍️ <b>تبچی</b>\n\n"
                f"<code>{p}تبچی روشن</code> — شروع\n"
                f"<code>{p}تبچی خاموش</code> — توقف\n"
                f"<code>{p}تنظیم تبچی [متن]</code> — تعیین متن\n"
                f"<code>{p}تنظیم زمان تبچی 5:0</code> — تعیین زمان\n"
                f"<code>{p}تنظیم تبچی در این چت</code> — مقصد: همین چت\n"
                f"<code>{p}تنظیم مقصد تمام چت ها</code> — مقصد: همه جا\n\n{SIG}",
                parse_mode="html",
            )
        except Exception as e:
            try:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass

    asyncio.create_task(_bootstrap(client))
