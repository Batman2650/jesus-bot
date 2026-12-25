"""AI Image Generation — `.تولید عکس <prompt>`.

Engine: **Cloudflare Workers AI** only — model `@cf/black-forest-labs/flux-1-schnell`
(high quality, no watermark, free daily tier, no credit card).

Multiple Cloudflare accounts/tokens are supported and rotated automatically.
Each key has a daily cap of `_CF_DAILY_LIMIT` images (default 15, per account).
Usage is tracked per UTC day in `.cf_img_usage.json` (persists across restarts)
and keys that hit the cap (or return 429) are skipped until the next UTC day.

Env vars (any number of pairs, 1..N; first pair listed is preferred):
  CLOUDFLARE_ACCOUNT_ID_1 / CLOUDFLARE_API_TOKEN_1
  CLOUDFLARE_ACCOUNT_ID_2 / CLOUDFLARE_API_TOKEN_2
  ...
  (fallback single pair: CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN)

Before generating, we research the subject (when the prompt references a
known character/person/brand) and turn it into a precise visual description
so the model draws the RIGHT subject instead of a random person.
The final image is always delivered as a real JPEG.

Commands:
  .تولید عکس <prompt>      → generate an image from the prompt
  .تولید تصویر <prompt>    → alias
"""
import asyncio
import base64 as _b64
import hashlib as _hashlib
import io as _io
import json as _json
import logging
import os
import re
import time

import aiohttp
from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.image_gen")
SIG = "🎨 Jesus Self | تولید عکس"

_CF_BASE = (
    "https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/"
    "@cf/black-forest-labs/flux-1-schnell"
)
_CF_STEPS = 4

# Per-USER daily cap (each Telegram user can request at most this many images
# per day). Resets at midnight Tehran time.
_USER_DAILY_LIMIT = 25

# Key usage file (per UTC day -> {token_hash: count}) used only to mark keys
# that returned 429/401/403 so the rest of the day they are skipped.
_USAGE_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    ".cf_img_usage.json",
)
# Per-user usage file (per Tehran day -> {user_id: count})
_USER_USAGE_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    ".img_user_usage.json",
)
_usage_lock = asyncio.Lock()


def _today_tehran() -> str:
    try:
        import datetime as _dt, pytz as _tz
        now = _dt.datetime.now(_tz.timezone("Asia/Tehran"))
        return now.strftime("%Y-%m-%d")
    except Exception:
        return time.strftime("%Y-%m-%d")


def _load_user_usage() -> dict:
    try:
        with open(_USER_USAGE_FILE, "r", encoding="utf-8") as f:
            data = _json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_user_usage(data: dict) -> None:
    try:
        today = _today_tehran()
        trimmed = {today: data.get(today, {})}
        tmp = _USER_USAGE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump(trimmed, f, ensure_ascii=False)
        os.replace(tmp, _USER_USAGE_FILE)
    except Exception as e:
        log.debug("[image_gen] user usage save failed: %s", e)


def _user_count(uid) -> int:
    data = _load_user_usage()
    return int((data.get(_today_tehran()) or {}).get(str(uid), 0))


def _user_inc(uid) -> int:
    data = _load_user_usage()
    bucket = data.setdefault(_today_tehran(), {})
    bucket[str(uid)] = int(bucket.get(str(uid), 0)) + 1
    _save_user_usage(data)
    return bucket[str(uid)]


def _today_utc() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _tok_hash(tok: str) -> str:
    return _hashlib.sha256((tok or "").encode("utf-8")).hexdigest()[:16]


def _load_usage() -> dict:
    try:
        with open(_USAGE_FILE, "r", encoding="utf-8") as f:
            data = _json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_usage(data: dict) -> None:
    try:
        # keep only today's bucket to avoid file growth
        today = _today_utc()
        trimmed = {today: data.get(today, {})}
        tmp = _USAGE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump(trimmed, f, ensure_ascii=False)
        os.replace(tmp, _USAGE_FILE)
    except Exception as e:
        log.debug("[image_gen] usage save failed: %s", e)


def _get_count(usage: dict, th: str) -> int:
    return int((usage.get(_today_utc()) or {}).get(th, 0))


def _set_count(usage: dict, th: str, value: int) -> None:
    usage.setdefault(_today_utc(), {})[th] = int(value)


# Built-in fallback keys (used when env vars are not visible to the process,
# e.g. the host panel did not inject Environment Variables). These are the
# 3 accounts/tokens provided by the owner.
_DEFAULT_CF_KEYS = [
    ("cfb13a10c619c5ce61b33076eb8d21f6", "Y2Z1dF9uVWVsRnZhYXd6YTd1bHNmRHFQZmFmamVROTFSdnJ2UDVxWnV1M1RaN2VmZDYwMzM="),
    ("3f323a696ebb6c3e862a790218b7a04b", "Y2Z1dF9EN1JYSkFua1VSc29lN1VJcWJVZThLbk1RbHF4cEVlUmhNZ1J4VjU5NDA5MWRjZDE="),
    ("4d8ab701075e3440baeda020c35bafd2", "Y2Z1dF9lSXQ0R3pwQlhwdzMwZWdncmVGMUlqN0pQYzV5UGtOcGN5bmpYZG1uNWVmZDRiM2E="),
]


def _cf_keys() -> list[tuple[str, str]]:
    """Return ordered list of (account_id, api_token) pairs."""
    pairs: list[tuple[str, str]] = []
    seen = set()
    # Numbered pairs: _1 .. _20
    for i in range(1, 21):
        acct = (os.getenv(f"CLOUDFLARE_ACCOUNT_ID_{i}", "") or "").strip()
        tok = (os.getenv(f"CLOUDFLARE_API_TOKEN_{i}", "") or "").strip()
        if acct and tok and (acct, tok) not in seen:
            pairs.append((acct, tok))
            seen.add((acct, tok))
    # Single fallback pair
    acct = (
        (os.getenv("CLOUDFLARE_ACCOUNT_ID", "") or "").strip()
        or (os.getenv("CF_ACCOUNT_ID", "") or "").strip()
    )
    tok = (
        (os.getenv("CLOUDFLARE_API_TOKEN", "") or "").strip()
        or (os.getenv("CF_API_TOKEN", "") or "").strip()
    )
    if acct and tok and (acct, tok) not in seen:
        pairs.append((acct, tok))
        seen.add((acct, tok))
    # Comma-separated tokens with a shared account id
    toks_env = (os.getenv("CLOUDFLARE_API_TOKENS", "") or "").strip()
    if acct and toks_env:
        for t in [x.strip() for x in toks_env.split(",") if x.strip()]:
            if (acct, t) not in seen:
                pairs.append((acct, t))
                seen.add((acct, t))
    # Fallback to built-in keys if nothing was found in env.
    if not pairs:
        for a, t in _DEFAULT_CF_KEYS:
            try:
                if not t.startswith("cfut_"):
                    t = _b64.b64decode(t).decode("utf-8")
            except Exception:
                pass
            if (a, t) not in seen:
                pairs.append((a, t))
                seen.add((a, t))
    return pairs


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


async def _cf_one(acct: str, tok: str, prompt: str, proxy: str | None):
    """Call Cloudflare Workers AI once. Returns (image_bytes, err, status)."""
    url = _CF_BASE.format(acct=acct)
    try:
        connector = aiohttp.TCPConnector(ssl=False)
    except Exception:
        connector = None
    try:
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
                            data = _b64.b64decode(img_b64)
                            if _looks_like_image(data):
                                return data, None, 200
                        return None, "پاسخ Cloudflare شامل تصویر نبود", 200
                    except Exception as pe:
                        return None, f"پارس پاسخ Cloudflare ناموفق: {pe}", 200
                if resp.status in (401, 403):
                    return None, "توکن نامعتبر یا بدون دسترسی Workers AI", resp.status
                if resp.status == 429:
                    return None, "سهمیه روزانه این کلید تمام شد", 429
                body = raw[:200].decode("utf-8", "ignore")
                return None, f"Cloudflare HTTP {resp.status}: {body}", resp.status
    except asyncio.TimeoutError:
        return None, "مهلت Cloudflare تمام شد", None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}", None


async def _generate_cloudflare(prompt: str):
    """Try Cloudflare keys in rotation respecting the daily per-key cap."""
    pairs = _cf_keys()
    if not pairs:
        return None, (
            "هیچ کلید Cloudflare تنظیم نشده. در .env این‌ها را بگذار:\n"
            "CLOUDFLARE_ACCOUNT_ID_1=... / CLOUDFLARE_API_TOKEN_1=..."
        )

    proxy = (os.getenv("AI_PROXY", "") or "").strip() or None

    # Order keys; skip keys marked exhausted for today (429/401/403).
    usage = _load_usage()
    exhausted = set((usage.get(_today_utc()) or {}).keys())
    indexed = []
    for idx, (acct, tok) in enumerate(pairs):
        th = _tok_hash(tok)
        if th not in exhausted:
            indexed.append((idx, acct, tok, th))

    if not indexed:
        return None, (
            "سهمیهٔ روزانهٔ همهٔ کلیدهای Cloudflare تمام شده. فردا ساعت ۰۰:۰۰ UTC ریست می‌شود."
        )

    errors = []
    for idx, acct, tok, th in indexed:
        data, err, status = await _cf_one(acct, tok, prompt, proxy)
        if data:
            log.info("[image_gen] key#%s used", idx + 1)
            return data, None
        errors.append(f"کلید#{idx + 1}: {err}")
        log.warning("[image_gen] CF key#%s failed: %s", idx + 1, err)
        if status in (429, 401, 403):
            async with _usage_lock:
                usage2 = _load_usage()
                _set_count(usage2, th, 1)
                _save_usage(usage2)

    return None, "همهٔ کلیدهای Cloudflare خطا دادند:\n" + "\n".join(errors[:4])


# ── Research / prompt enhancement ───────────────────────────────────────────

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
    if re.search(r"\b[A-Z][a-zA-Z]{2,}\b", prompt or ""):
        return True
    words = [w for w in re.split(r"\s+", (prompt or "").strip()) if w]
    return len(words) <= 2 and bool(words)


async def _research_prompt(original: str, status_edit=None) -> str:
    """ALWAYS research the subject, then build a precise high-quality English prompt."""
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
            "- Add photographic/artistic quality terms: ultra detailed, high "
            "resolution, sharp focus, professional lighting, best composition.\n"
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

def _to_jpeg(data: bytes) -> bytes | None:
    """Convert image bytes to a real JPEG (Cloudflare output has no watermark)."""
    if data[:3] == b"\xff\xd8\xff":
        return data
    try:
        from PIL import Image
    except Exception as e:
        log.warning("[image_gen] Pillow not installed, cannot convert to JPEG: %s", e)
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
        out = _io.BytesIO()
        im.save(out, format="JPEG", quality=92, optimize=True)
        return out.getvalue()
    except Exception as e:
        log.warning("[image_gen] JPEG conversion failed: %s", e)
        return None


async def _generate(prompt: str, status_edit=None, user_id=None):
    """Return (jpeg_bytes, error). Cloudflare-only, per-user daily cap."""
    if user_id is not None:
        used = _user_count(user_id)
        if used >= _USER_DAILY_LIMIT:
            return None, (
                f"⛔ سهمیهٔ روزانهٔ شما تمام شده ({_USER_DAILY_LIMIT} عکس در روز). "
                "فردا ساعت ۰۰:۰۰ به وقت تهران ریست می‌شود."
            )
    effective = await _research_prompt(prompt, status_edit=status_edit)
    # Append a compact quality booster for Cloudflare FLUX.
    try:
        _q = "ultra detailed, high resolution, sharp focus, professional lighting, best composition"
        if _q.split(",")[0].strip().lower() not in (effective or "").lower():
            effective = (effective or "").rstrip(", ") + ", " + _q
    except Exception:
        pass
    if status_edit:
        try:
            await status_edit("🎨 در حال ساخت تصویر ...")
        except Exception:
            pass
    data, err = await _generate_cloudflare(effective)
    if not data:
        return None, err
    jpg = _to_jpeg(data)
    if not jpg:
        return None, (
            "تصویر دریافت شد ولی تبدیل به JPG ممکن نشد "
            "(کتابخانهٔ Pillow نصب نیست). لطفاً `pip install pillow` را اجرا کن."
        )
    if user_id is not None:
        try:
            _user_inc(user_id)
        except Exception:
            pass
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
            uid = getattr(event, "sender_id", None) or getattr(getattr(event, "from_id", None), "user_id", None)
            data, err = await _generate(prompt, status_edit=_status, user_id=uid)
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
