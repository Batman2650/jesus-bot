"""AI Image Generation — `.تولید عکس <prompt>`.

Uses the Pollinations image API. Two routes are supported:

1) Authenticated (recommended) — `gen.pollinations.ai/image/{prompt}` with
   `Authorization: Bearer $POLLINATIONS_API_KEY` (free key from
   https://enter.pollinations.ai). Models: `flux`, `zimage`, `sana`, ...
2) Legacy anonymous — `image.pollinations.ai/prompt/{prompt}` which no longer
   requires a key but is rate-limited to ~1 image per 45s per IP and capped at
   768x768. When it is rate-limited it returns HTTP 402 with a JSON body
   `{"code":"FREE_LIMIT"}`.

Before generating, we research the subject (when the prompt references a
known character/person/brand, or on demand) and turn it into a precise visual
description so the model draws the RIGHT subject instead of a random person.
The final image is always delivered as a real JPEG.

Commands:
  .تولید عکس <prompt>      → generate an image from the prompt
  .تولید تصویر <prompt>    → alias
"""
import asyncio
import io as _io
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

# Cloudflare Workers AI (primary engine) — free daily tier (10k neurons/day ≈ 170
# FLUX.1-schnell images), NO credit card, NO watermark. Needs only Account ID +
# API token (template "Workers AI").
_CF_BASE = "https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/flux-1-schnell"
_CF_STEPS = 4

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


def _cf_creds() -> tuple[str, str]:
    """Cloudflare Workers AI credentials: (account_id, api_token)."""
    acct = (
        (os.getenv("CLOUDFLARE_ACCOUNT_ID", "") or "").strip()
        or (os.getenv("CF_ACCOUNT_ID", "") or "").strip()
    )
    tok = (
        (os.getenv("CLOUDFLARE_API_TOKEN", "") or "").strip()
        or (os.getenv("CF_API_TOKEN", "") or "").strip()
    )
    return acct, tok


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
    if head[:3] == b"\xff\xd8\xff":
        return True
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if head[:4] == b"RIFF" and b"WEBP" in data[:32]:
        return True
    return False


async def _fetch(url: str, headers: dict | None = None, timeout: int = 120):
    """Fetch a URL and return (image_bytes, error_message)."""
    proxy = (os.getenv("AI_PROXY", "") or "").strip() or None
    last_err = "نامشخص"
    for attempt in range(3):
        try:
            # IMPORTANT: create a fresh connector per attempt. Reusing one
            # connector across `ClientSession`s raises `RuntimeError: Session is
            # closed` as soon as the previous session closed it.
            try:
                connector = aiohttp.TCPConnector(ssl=False)
            except Exception:
                connector = None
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


async def _generate_cloudflare(prompt: str):
    """Cloudflare Workers AI FLUX.1-schnell. Returns (image_bytes, error)."""
    acct, tok = _cf_creds()
    if not acct or not tok:
        return None, "کلید Cloudflare تنظیم نشده"
    url = _CF_BASE.format(acct=acct)
    proxy = (os.getenv("AI_PROXY", "") or "").strip() or None
    last_err = "نامشخص"
    for attempt in range(2):
        try:
            try:
                connector = aiohttp.TCPConnector(ssl=False)
            except Exception:
                connector = None
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=120),
                connector=connector,
            ) as session:
                payload = {"prompt": prompt[:2048], "steps": _CF_STEPS}
                async with session.post(
                    url,
                    json=payload,
                    proxy=proxy,
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "Content-Type": "application/json",
                    },
                ) as resp:
                    raw = await resp.read()
                    if resp.status == 200:
                        try:
                            js = _json.loads(raw.decode("utf-8", "ignore"))
                            img_b64 = (js.get("result") or {}).get("image")
                            if img_b64:
                                import base64 as _b64
                                data = _b64.b64decode(img_b64)
                                if _looks_like_image(data):
                                    return data, None
                            last_err = "پاسخ Cloudflare شامل تصویر نبود"
                        except Exception as pe:
                            last_err = f"پارس پاسخ Cloudflare ناموفق: {pe}"
                    elif resp.status in (401, 403):
                        return None, "توکن Cloudflare نامعتبر یا دسترسی Workers AI ندارد."
                    elif resp.status == 429:
                        return None, (
                            "سهمیهٔ روزانهٔ Cloudflare Workers AI تمام شد (هر روز ۰۰:۰۰ UTC ریست می‌شود)."
                        )
                    else:
                        last_err = f"Cloudflare HTTP {resp.status}: {raw[:150].decode('utf-8', 'ignore')}"
                    log.warning("[image_gen] CF HTTP %s attempt %s", resp.status, attempt + 1)
        except asyncio.TimeoutError:
            last_err = "مهلت Cloudflare تمام شد"
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            log.warning("[image_gen] CF attempt %s failed: %s", attempt + 1, last_err)
        if attempt < 1:
            await asyncio.sleep(2)
    return None, last_err


async def _generate_raw(prompt: str):
    """Return (image_bytes, error).

    Order: Cloudflare Workers AI (FLUX.1-schnell, no watermark) → Pollinations
    authenticated (if a key exists) → Pollinations legacy anonymous.
    """
    # 1) Cloudflare Workers AI — primary
    cf_acct, cf_tok = _cf_creds()
    if cf_acct and cf_tok:
        data, cf_err = await _generate_cloudflare(prompt)
        if data:
            return data, None
        log.warning("[image_gen] Cloudflare failed (%s); falling back to Pollinations", cf_err)

    # 2) Pollinations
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

    return await _fetch(_legacy_url(prompt))


# ── Research / prompt enhancement ───────────────────────────────────────────

# Words that usually mean the user wants a specific, well-known subject rather
# than a generic scene. If any of these appear, we research the subject first.
_NAMED_HINTS = (
    "بتمن", "batman", "سوپرمن", "superman", "اسپایدرمن", "spiderman",
    "ایرون من", "iron man", "ironman", "هالک", "hulk", "تور", "thor",
    "جکر", "joker", "هارلی", "harley", "دونالد ترامپ", "ترامپ", "trump",
    "مسی", "messi", "رونالدو", "ronaldo", "نیمار", "neymar",
    "اینشتین", "einstein", "تسلا", "tesla", "ایلان ماسک", "elon musk",
    "ناروتو", "naruto", "گاتس", "guts", "لوفی", "luffy", "گوکو", "goku",
    "پیکاسو", "picasso", "ون گوگ", "van gogh",
    "آرتور مورگان", "arthur morgan", "رد دد", "red dead", "rdr2",
    "جوئل", "joel", "الی", "ellie", "لاست آو آس", "last of us",
    "کریتوس", "kratos", "آتوس", "atreus", "گاد آو وار", "god of war",
    "جرالت", "geralt", "ویچر", "witcher", "سیری", "ciri",
    "تایلر", "tyler", "پیک", "peak",
)


def _needs_research(prompt: str) -> bool:
    low = (prompt or "").lower()
    if any(h in low for h in _NAMED_HINTS):
        return True
    # Proper-noun-ish: Latin capitalised word (e.g. "Batman"), or a short prompt
    # with only 1-2 words that sounds like a name.
    if re.search(r"\b[A-Z][a-zA-Z]{2,}\b", prompt or ""):
        return True
    words = [w for w in re.split(r"\s+", (prompt or "").strip()) if w]
    return len(words) <= 2 and bool(words)


async def _research_prompt(original: str, status_edit=None) -> str:
    """Turn a short/ambiguous request into a precise English image prompt.

    For named characters/people the model otherwise hallucinates a random
    subject (e.g. asked for Batman → drew a random girl). We search the web
    for the subject, then ask the LLM to write a detailed visual prompt
    describing the correct appearance, costume, colours, and composition.
    """
    if not _needs_research(original):
        return original

    research = ""
    try:
        from selfbot.plugins import jesus_ai as _jai
        if status_edit:
            try:
                await status_edit("🔎 در حال تحقیق دربارهٔ سوژه ...")
            except Exception:
                pass
        research = await _jai._web_search(original) or ""
    except Exception as e:
        log.warning("[image_gen] research search failed: %s", e)
        research = ""

    if status_edit:
        try:
            await status_edit("🧠 در حال تبدیل توضیحات به پرامپت تصویری ...")
        except Exception:
            pass

    try:
        from selfbot.plugins import jesus_ai as _jai
        sys_prompt = (
            "You are an expert prompt engineer for an image-generation model "
            "(Flux). Convert the user's request into ONE detailed English image "
            "prompt that accurately depicts the requested subject. "
            "Rules:\n"
            "- Identify the exact character/person/brand the user means and "
            "describe their real, canonical visual appearance with EXTREME "
            "facial specificity: face shape, jawline, beard/stubble, hair colour "
            "and style, eye colour, eyebrows, age, ethnicity/skin tone, scars, "
            "plus costume, mask, colours, emblem, physique and art style.\n"
            "- Likeness matters: the face MUST match the character's real "
            "appearance from the source material. Use the web research for "
            "accurate facial and costume details.\n"
            "- NEVER invent an unrelated subject; if the user asked for Batman, "
            "the prompt MUST describe Batman (dark cowl with pointed ears, "
            "cape, bat emblem, etc.), NOT a random person.\n"
            "- Keep the user's intent, pose, scene and mood.\n"
            "- Do not include any text, logo, watermark or caption in the image.\n"
            "- Output ONLY the English prompt, no explanations, no quotes, "
            "max 150 words.\n"
        )
        user_msg = f"User request: {original}"
        if research:
            user_msg += f"\n\nWeb research (use for accurate visual details):\n{research[:2500]}"
        enhanced = await _jai.get_ai_response(user_msg, system=sys_prompt)
        if enhanced and not enhanced.startswith("❌"):
            enhanced = enhanced.strip().strip('"').strip()
            if enhanced:
                return enhanced[:1200]
    except Exception as e:
        log.warning("[image_gen] prompt enhancement failed: %s", e)

    return original


# ── JPEG conversion ─────────────────────────────────────────────────────────

def _to_jpeg(data: bytes, crop_watermark: bool = False) -> bytes | None:
    """Convert image bytes to JPEG.

    `crop_watermark=True` crops the bottom 7% (Pollinations anonymous logo).
    Cloudflare output has no watermark so we don't crop it.
    """
    try:
        from PIL import Image
    except Exception as e:
        log.warning("[image_gen] Pillow not installed, cannot convert to JPEG: %s", e)
        # Without Pillow we cannot crop the watermark; return raw if it's JPEG.
        return data if data[:3] == b"\xff\xd8\xff" else None
    try:
        im = Image.open(_io.BytesIO(data))
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            try:
                bg.paste(im, mask=im.split()[-1] if im.mode == "RGBA" else None)
                im = bg
            except Exception:
                im = im.convert("RGB")
        else:
            im = im.convert("RGB")
        if crop_watermark:
            # Pollinations draws a small `pollinations.ai` logo in the bottom-right
            # corner of anonymous/free images. Crop the bottom strip to remove it.
            try:
                w, h = im.size
                crop_h = int(h * 0.07)
                if crop_h > 0 and h - crop_h > 200:
                    im = im.crop((0, 0, w, h - crop_h))
            except Exception:
                pass
        out = _io.BytesIO()
        im.save(out, format="JPEG", quality=92, optimize=True)
        return out.getvalue()
    except Exception as e:
        log.warning("[image_gen] JPEG conversion failed: %s", e)
        return None


async def _generate(prompt: str, status_edit=None):
    """Return (jpeg_bytes, error)."""
    effective = await _research_prompt(prompt, status_edit=status_edit)
    if status_edit:
        try:
            await status_edit("🎨 در حال ساخت تصویر ...")
        except Exception:
            pass
    cf_acct, cf_tok = _cf_creds()
    _used_cf = bool(cf_acct and cf_tok)
    data, err = await _generate_raw(effective)
    if not data:
        return None, err
    # Only crop the watermark strip when the image likely came from Pollinations.
    jpg = _to_jpeg(data, crop_watermark=not _used_cf)
    if not jpg:
        return None, (
            "تصویر دریافت شد ولی تبدیل به JPG ممکن نشد "
            "(کتابخانهٔ Pillow نصب نیست). لطفاً `pip install pillow` را اجرا کن."
        )
    return jpg, None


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

        async def _status(msg):
            try:
                await event.edit(msg)
            except Exception:
                pass

        try:
            data, err = await _generate(prompt, status_edit=_status)
            if not data:
                msg = err or "ساخت تصویر ناموفق بود. دوباره تلاش کن."
                await event.edit(f"❌ {msg}", parse_mode="html")
                return
            caption = f"🎨 <b>تولید شده با AI</b>\n\n<i>{prompt[:300]}</i>\n\n{SIG}"
            try:
                _bio = _io.BytesIO(data)
                _bio.name = "jesus_image.jpg"
                await client.send_file(
                    event.chat_id,
                    file=_bio,
                    caption=caption,
                    parse_mode="html",
                    force_document=False,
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
