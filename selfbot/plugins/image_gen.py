"""AI Image Generation — `.تولید عکس <prompt>`.

Uses the Pollinations image API. Two routes are supported:

1) Authenticated (recommended) — `gen.pollinations.ai/image/{prompt}` with
   `Authorization: Bearer $POLLINATIONS_API_KEY` (free key from
   https://enter.pollinations.ai). Models: `flux`, `zimage`, `sana`, ...
2) Legacy anonymous — `image.pollinations.ai/prompt/{prompt}` which no longer
   requires a key but is rate-limited to ~1 image per 45s per IP and capped at
   768x768. When it is rate-limited it returns HTTP 402 with a JSON body
   `{"code":"FREE_LIMIT"}`.

Commands:
  .تولید عکس <prompt>      → generate an image from the prompt
  .تولید تصویر <prompt>    → alias
"""
import asyncio
import json as _json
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

_LEGACY_BASE = "https://image.pollinations.ai/prompt/"
_GEN_BASE = "https://gen.pollinations.ai/image/"

# Models tried in order on the authenticated endpoint. `flux` is the highest
# quality free-tier model; `sana` is the fast fallback.
_AUTH_MODELS = ("flux", "zimage", "sana")

# Keep the legacy free tier within its hard 768px cap so it never 500s.
_LEGACY_SIZE = 768


def _api_key() -> str:
    return (
        (os.getenv("POLLINATIONS_API_KEY", "") or "").strip()
        or (os.getenv("IMAGE_API_KEY", "") or "").strip()
    )


def _legacy_url(prompt: str) -> str:
    enc = urllib.parse.quote(prompt.strip(), safe="")
    seed = int(time.time() * 1000) % 1000000
    return (
        f"{_LEGACY_BASE}{enc}"
        f"?width={_LEGACY_SIZE}&height={_LEGACY_SIZE}"
        f"&model=flux&nologo=true&seed={seed}"
    )


def _gen_url(prompt: str, model: str) -> str:
    enc = urllib.parse.quote(prompt.strip(), safe="")
    seed = int(time.time() * 1000) % 1000000
    return f"{_GEN_BASE}{enc}?model={model}&width=1024&height=1024&nologo=true&seed={seed}"


def _looks_like_image(data: bytes) -> bool:
    if not data or len(data) < 1024:
        return False
    head = data[:16]
    # JPEG
    if head[:3] == b"\xff\xd8\xff":
        return True
    # PNG
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    # GIF
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return True
    # WebP: RIFF....WEBP
    if head[:4] == b"RIFF" and b"WEBP" in data[:32]:
        return True
    return False


async def _fetch(url: str, headers: dict | None = None, timeout: int = 120):
    """Fetch a URL and return (image_bytes, error_message).

    - image_bytes is not None only when the response really is an image.
    - error_message is a short human-readable Persian reason on failure.
    """
    proxy = (os.getenv("AI_PROXY", "") or "").strip() or None
    try:
        connector = aiohttp.TCPConnector(ssl=False)
    except Exception:
        connector = None

    last_err = "نامشخص"
    for attempt in range(3):
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout),
                connector=connector,
            ) as session:
                async with session.get(
                    url,
                    proxy=proxy,
                    headers=headers or {"User-Agent": "Mozilla/5.0"},
                ) as resp:
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if resp.status == 200:
                        data = await resp.read()
                        if _looks_like_image(data) or ctype.startswith("image/"):
                            return data, None
                        # 200 but not an image — usually a JSON error body.
                        snippet = ""
                        try:
                            snippet = data[:300].decode("utf-8", "ignore")
                        except Exception:
                            pass
                        last_err = f"پاسخ سرور تصویر نبود: {snippet[:120]}"
                        log.warning("[image_gen] non-image 200: %s", snippet[:200])
                    elif resp.status in (401, 403):
                        return None, "کلید Pollinations نامعتبر یا منقضی است."
                    elif resp.status == 402:
                        # Rate limit / quota on the legacy free tier.
                        body = ""
                        try:
                            body = await resp.text()
                        except Exception:
                            pass
                        if "FREE_LIMIT" in body:
                            return None, (
                                "محدودیت نرخ Pollinations فعال شد (هر ۴۵ ثانیه یک تصویر). "
                                "کمی بعد دوباره امتحان کن، یا برای سرعت بیشتر "
                                "`POLLINATIONS_API_KEY` را در .env بگذار."
                            )
                        last_err = f"HTTP 402 — {body[:120]}"
                    elif resp.status == 429:
                        return None, (
                            "سرویس تصویر فعلاً شلوغ/محدود است. ۳۰–۶۰ ثانیه بعد دوباره امتحان کن."
                        )
                    elif resp.status >= 500:
                        last_err = f"خطای موقت سرور (HTTP {resp.status})"
                    else:
                        last_err = f"HTTP {resp.status}"
                    log.warning(
                        "[image_gen] HTTP %s attempt %s (%s)",
                        resp.status, attempt + 1, ctype or "no-ctype",
                    )
        except asyncio.TimeoutError:
            last_err = "مهلت دریافت تصویر تمام شد (سرویس کند است)"
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            log.warning("[image_gen] attempt %s failed: %s", attempt + 1, last_err)
        if attempt < 2:
            await asyncio.sleep(2 + attempt * 2)
    return None, last_err


async def _generate(prompt: str):
    """Return (image_bytes, error). Uses auth endpoint if a key exists, else legacy."""
    key = _api_key()
    if key:
        headers = {
            "Authorization": f"Bearer {key}",
            "User-Agent": "Mozilla/5.0",
        }
        last = "نامشخص"
        for model in _AUTH_MODELS:
            data, err = await _fetch(_gen_url(prompt, model), headers=headers)
            if data:
                return data, None
            last = err or last
            log.warning("[image_gen] model %s failed: %s", model, last)
        return None, last

    # No key → legacy anonymous route.
    return await _fetch(_legacy_url(prompt))


def register(client) -> None:
    p = config.PREFIX or "."
    ep = re.escape(p)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}تولید\s+(?:عکس|تصویر)\s+(.+)$"))
    async def cmd_image(event):
        prompt = (event.pattern_match.group(1) or "").strip()
        if not prompt:
            await event.edit(
                "⚠️ پرامپت بده. مثال: <code>.تولید عکس یک گربه فضانورد</code>",
                parse_mode="html",
            )
            return
        await event.edit("🎨 در حال ساخت تصویر ... (چند ثانیه صبر کن)")
        try:
            data, err = await _generate(prompt)
            if not data:
                msg = err or "ساخت تصویر ناموفق بود. دوباره تلاش کن."
                await event.edit(f"❌ {msg}", parse_mode="html")
                return
            caption = f"🎨 <b>تولید شده با AI</b>\n\n<i>{prompt[:300]}</i>\n\n{SIG}"
            try:
                await client.send_file(
                    event.chat_id,
                    file=data,
                    caption=caption,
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
            log.exception("[image_gen] error: %s", e)
            try:
                await event.edit(f"❌ خطا: <code>{e}</code>", parse_mode="html")
            except Exception:
                pass
