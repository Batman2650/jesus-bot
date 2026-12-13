"""Core commands: .help, .ping, .info."""
import platform
import time

from telethon import events

from selfbot import __version__
from selfbot.config import config


HELP_TEXT = """🤖 **𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭 — Commands**

• `.help` — this menu
• `.ping` — latency check
• `.info` — account & version info
• `.say <text>` — text ➜ voice 🎙
• `.song <name>` — search & send music 🎵
• `.ad <text>` — broadcast an ad to chats 📢
• `.افزودن ایموجی پریمیوم ✨ 😁` — ثبت ایموجی پریمیوم در Saved Messages 🌟

**Auto features:**
• 📸 Timed photo/video saver (DM)
"""


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}help$"))
    async def help_cmd(event: events.NewMessage.Event) -> None:
        await event.edit(HELP_TEXT)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(ping|پینگ)$"))
    async def ping_cmd(event: events.NewMessage.Event) -> None:
        start = time.perf_counter()
        msg = await event.edit("🏓 در حال اندازه‌گیری...")
        ms = (time.perf_counter() - start) * 1000
        
        if ms < 350:
            status = "عالی ⚡️"
            color = "🟢"
        elif ms < 800:
            status = "خوب ✅"
            color = "🟡"
        elif ms < 1200:
            status = "متوسط ⚠️"
            color = "🟠"
        else:
            status = "ضعیف 🐢"
            color = "🔴"
            
        text = (
            "🏓 <b>پونگ!</b>\n\n"
            f"⏱ <b>تاخیر سلف‌بات:</b> <code>{ms:.0f} ms</code>\n"
            f"{color} <b>وضعیت سرعت:</b> {status}"
        )
        await msg.edit(text, parse_mode="HTML")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}info$"))
    async def info_cmd(event: events.NewMessage.Event) -> None:
        me = await event.client.get_me()
        text = (
            f"👤 **{me.first_name}** (@{me.username or '-'})\n"
            f"🆔 `{me.id}`\n"
            f"📦 𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭 `v{__version__}`\n"
            f"🖥 `{platform.system()} {platform.release()}`"
        )
        await event.edit(text)
