"""Translator: independent of AI providers (uses free Google Translate endpoint).

- `.ترجمه` (reply or inline text) → auto-detect:
    Latin/English text → Persian
    Persian text → English
Edits the user's own message in-place.
"""
import re
import asyncio
import aiohttp
import html
import time
from telethon import events

from selfbot.config import config

_PERSIAN = re.compile(r"[\u0600-\u06FF]")


_TRANSLATION_CACHE = {}
_CACHE_TTL = 1800
_CACHE_MAX = 512
_CHUNK_SIZE = 2800
_TRANSLATION_SEMAPHORE = asyncio.Semaphore(4)


def _split_text(text: str, limit: int = _CHUNK_SIZE):
    """Split long text without dropping words or characters."""
    remaining = (text or "").strip()
    chunks = []
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit + 1)
        if cut < limit // 2:
            cut = remaining.rfind(" ", 0, limit + 1)
        if cut <= 0:
            cut = limit
        else:
            cut += 1
        chunks.append(remaining[:cut])
        remaining = remaining[cut:]
    if remaining:
        chunks.append(remaining)
    return chunks


def _cache_get(target_lang: str, text: str):
    key = (target_lang, text)
    entry = _TRANSLATION_CACHE.get(key)
    if entry is None:
        return None
    expires, result = entry
    if expires <= time.monotonic():
        _TRANSLATION_CACHE.pop(key, None)
        return None
    return result


def _cache_put(target_lang: str, text: str, result: str):
    if len(_TRANSLATION_CACHE) >= _CACHE_MAX:
        _TRANSLATION_CACHE.pop(next(iter(_TRANSLATION_CACHE)), None)
    _TRANSLATION_CACHE[(target_lang, text)] = (time.monotonic() + _CACHE_TTL, result)


async def _gtranslate(session, text: str, target_lang: str) -> str:
    """Google's public translation endpoint; no API key or AI SDK required."""
    for host in ("translate.googleapis.com", "translate.google.com"):
        try:
            params = {"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t", "q": text}
            url = "https" + chr(58) + chr(47) * 2 + host + "/translate_a/single"
            async with session.get(url, params=params) as response:
                if response.status != 200:
                    continue
                data = await response.json(content_type=None)
                if not isinstance(data, list) or not data or not isinstance(data[0], list):
                    continue
                result = "".join(part[0] for part in data[0] if part and part[0]).strip()
                if result:
                    return html.unescape(result)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
            print(f"[TRANSLATE] Google {host} failed: {type(exc).__name__}")
    return ""


async def _mymemory(session, text: str, target_lang: str) -> str:
    """Secondary public translation provider."""
    try:
        pair = "fa|en" if target_lang == "en" else "en|fa"
        async with session.get(
            "https" + chr(58) + chr(47) * 2 + "api.mymemory.translated.net/get",
            params={"q": text, "langpair": pair},
        ) as response:
            if response.status != 200:
                return ""
            data = await response.json(content_type=None)
            result = (data.get("responseData", {}).get("translatedText") or "").strip()
            if result and not result.lower().startswith("warning:"):
                return html.unescape(result)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
        print(f"[TRANSLATE] MyMemory failed: {type(exc).__name__}")
    return ""


async def _libretranslate(session, text: str, target_lang: str) -> str:
    """Last-resort public LibreTranslate provider."""
    try:
        payload = {"q": text, "source": "auto", "target": target_lang, "format": "text"}
        url = "https" + chr(58) + chr(47) * 2 + "libretranslate.com/translate"
        async with session.post(url, json=payload) as response:
            if response.status != 200:
                return ""
            data = await response.json(content_type=None)
            result = (data.get("translatedText") or "").strip()
            return html.unescape(result) if result else ""
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
        print(f"[TRANSLATE] LibreTranslate failed: {type(exc).__name__}")
    return ""


async def _translate_chunk(session, text: str, target_lang: str) -> str:
    cached = _cache_get(target_lang, text)
    if cached is not None:
        return cached
    async with _TRANSLATION_SEMAPHORE:
        for provider in (_gtranslate, _mymemory, _libretranslate):
            result = await provider(session, text, target_lang)
            if result:
                _cache_put(target_lang, text, result)
                return result
    return ""


async def _translate(text: str, target_lang: str) -> str:
    """Translate long text concurrently in chunks, without an AI API key."""
    chunks = _split_text(text)
    if not chunks:
        return ""
    timeout = aiohttp.ClientTimeout(total=10, connect=4, sock_read=8)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; JesusSelfTranslator/1.0)"}
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            results = await asyncio.gather(*(
                _translate_chunk(session, chunk, target_lang) for chunk in chunks
            ))
        if any(not result for result in results):
            return ""
        return "".join(results)
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        print(f"[TRANSLATE] request failed: {type(exc).__name__}: {exc}")
        return ""


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}ترجمه(\s|$)"))
    async def translate(event: events.NewMessage.Event) -> None:
        raw = event.raw_text or ""
        body = raw[len(p) + len("ترجمه"):].strip()
        if not body and event.is_reply:
            try:
                replied = await event.get_reply_message()
                body = (replied.raw_text or "").strip() if replied else ""
            except Exception:
                body = ""
        if not body:
            await event.edit(f"❌ متنی برای ترجمه پیدا نشد.\n\nمثال: <code>{p}ترجمه Hello world</code>", parse_mode="html")
            return

        target = "fa" if not _PERSIAN.search(body) else "en"
        label = "انگلیسی → فارسی" if target == "fa" else "فارسی → انگلیسی"

        result = await _translate(body, target)
        if not result:
            await event.edit("❌ سرویس‌های ترجمه فعلاً پاسخ نمی‌دهند. کمی بعد دوباره تلاش کن.")
            return

        # Telegram message size is limited; send the complete result in consecutive parts.
        parts = _split_text(result, 3500)
        first = f"🌐 ترجمه ({label}):\n\n{parts[0]}"
        try:
            await event.edit(first, parse_mode=None)
        except Exception as exc:
            print(f"[TRANSLATE] edit failed: {type(exc).__name__}: {exc}")
            try:
                await event.reply(first, parse_mode=None)
            except Exception as send_exc:
                print(f"[TRANSLATE] first part failed: {type(send_exc).__name__}: {send_exc}")
                return
        for part in parts[1:]:
            try:
                await event.reply(part, parse_mode=None)
            except Exception as exc:
                print(f"[TRANSLATE] continuation failed: {type(exc).__name__}: {exc}")
                break
