"""AI Image Generation — `.تولید عکس <prompt>`.

Uses the free Pollinations image API (Flux model) to generate high-quality
images from a text prompt. The full prompt is preserved (only URL-encoded).

Commands:
  .تولید عکس <prompt>      → generate an image from the prompt
  .تولید تصویر <prompt>    → alias
"""
import asyncio
import logging
import os
import re
import time
import urllib.parse

import aiohttp
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.image_gen")
SIG = "🎨 Jesus Self | تولید عکس"

# Pollinations image endpoint (Flux = high quality, enhance=true improves prompt)
_POLL_BASE = "https://image.pollinations.ai/prompt/"


def _build_url(prompt: str) -> str:
    """Build a Pollinations image URL preserving the full prompt."""
    enc = urllib.parse.quote(prompt.strip(), safe="")
    seed = int(time.time() * 1000) % 1000000
    # width/height 1024 -> high resolution; enhance=true -> better prompt adherence
    return (
        f"{_POLL_BASE}{enc}"
        f"?width=1024&height=1024&model=flux&nologo=true&enhance=true&seed={seed}"
    )


async def _download_image(url: str, timeout: int = 90) -> bytes | None:
    """Download image bytes with retry (Pollinations can be slow)."""
    proxy = (os.getenv("AI_PROXY", "") or "").strip() or None
    try:
        connector = aiohttp.TCPConnector(ssl=False)
    except Exception:
        connector = None
    for attempt in range(3):
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout),
                connector=connector,
            ) as session:
                async with session.get(url, proxy=proxy, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        if data and len(data) > 2048:
                            return data
                    else:
                        log.warning(f"[image_gen] HTTP {resp.status} attempt {attempt+1}")
        except Exception as e:
            log.warning(f"[image_gen] attempt {attempt+1} failed: {type(e).__name__}: {e}")
        await asyncio.sleep(2)
    return None


def register(client) -> None:
    p = config.PREFIX or "."
    ep = re.escape(p)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}تولید\s+(?:عکس|تصویر)\s+(.+)$"))
    async def cmd_image(event):
        prompt = (event.pattern_match.group(1) or "").strip()
        if not prompt:
            await event.edit("⚠️ پرامپت بده. مثال: <code>.تولید عکس یک گربه فضانورد</code>", parse_mode="html")
            return
        await event.edit("🎨 در حال ساخت تصویر ... (چند ثانیه صبر کن)")
        try:
            url = _build_url(prompt)
            data = await _download_image(url)
            if not data:
                await event.edit("❌ ساخت تصویر ناموفق بود. دوباره تلاش کن.")
                return
            try:
                await client.send_file(
                    event.chat_id,
                    file=data,
                    caption=f"🎨 <b>تولید شده با AI</b>\n\n<i>{prompt[:300]}</i>\n\n{SIG}",
                    parse_mode="html",
                )
            except Exception as e:
                await event.edit(f"❌ ارسال تصویر ناموفق: <code>{e}</code>", parse_mode="html")
                return
            try:
                await event.delete()
            except Exception:
                pass
        except Exception as e:
            log.exception(f"[image_gen] error: {e}")
            try:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass
