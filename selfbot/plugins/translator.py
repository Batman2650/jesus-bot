"""Translator: free Google/MyMemory/LibreTranslate, no AI keys.

Features:
- `.ترجمه` (reply or inline text) → auto-detect Persian↔English
- Emojis are preserved across translation via placeholder tokens
- Concurrent provider race (fastest answer wins) with short timeouts
- Output is wrapped in a monospace block so one tap copies everything
"""
import os
import re
import asyncio
import aiohttp
import html
import time
import urllib.parse
from telethon import events

from selfbot.config import config

_PERSIAN = re.compile(r"[\u0600-\u06FF]")

# Letters-only Persian (excludes Persian/Arabic digits ۰-۹ / ٠-٩) — used for
# language detection so «Hello ۰!» is correctly detected as ENGLISH, not Persian.
_PERSIAN_LETTERS = re.compile(r"[\u0621-\u064A\u0670-\u06D3\u06FA-\u06FF]")
_LATIN_LETTERS = re.compile(r"[A-Za-z]")


def _lang_counts(text: str):
    t = text or ""
    return len(_PERSIAN_LETTERS.findall(t)), len(_LATIN_LETTERS.findall(t))


def _detect_lang(text: str):
    """Return 'fa', 'en', or None (no letters at all)."""
    fa, en = _lang_counts(text)
    if fa == 0 and en == 0:
        return None
    return "fa" if fa > en else "en"


def _line_lang(line: str):
    """Language of a single line, or None for neutral lines (numbers/emoji/empty)."""
    return _detect_lang(line)

# Broad emoji matcher (symbols, emoticons, pictographs, dingbats, flags, ZWJ).
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F000-\U0001F2FF"
    "\U00002190-\U000021FF"
    "\U00002B00-\U00002BFF"
    "\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)

_TRANSLATION_CACHE = {}
_CACHE_TTL = 1800
_CACHE_MAX = 512
_CHUNK_SIZE = 2800
_TRANSLATION_SEMAPHORE = asyncio.Semaphore(6)


def _split_text(text: str, limit: int = _CHUNK_SIZE):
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


def _mask_emojis(text: str):
    """Replace emojis with stable placeholders so translation cannot drop them."""
    if not text:
        return text, {}
    stash = {}

    def _sub(m):
        token = f"[[E{len(stash)}]]"
        stash[token] = m.group(0)
        return f" {token} "

    masked = _EMOJI_RE.sub(_sub, text)
    return masked, stash


def _restore_emojis(text: str, stash: dict) -> str:
    if not stash:
        return text or ""
    out = text or ""
    for token, emoji in stash.items():
        # Some providers add/remove surrounding spaces around tokens; be forgiving.
        out = out.replace(f" {token} ", emoji)
        out = out.replace(token, emoji)

    # Leftover mangled tokens like [ E0 ], [E0], [[E0 ]] — replace by index only.
    def _sub(m):
        return stash.get(f"[[E{m.group(1)}]]", m.group(0))

    out = re.sub(r"\[+\s*E\s*(\d+)\s*\]+\s*", _sub, out)
    return out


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
    for host in ("translate.googleapis.com", "translate.google.com"):
        try:
            params = {"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t", "hl": "en", "q": text}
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
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
            continue
    return ""


async def _google_clients5(session, text: str, target_lang: str) -> str:
    """Second Google endpoint (dict-chrome-ex): different edge, same engine."""
    try:
        async with session.get(
            "https://clients5.google.com/translate_a/t",
            params={"client": "dict-chrome-ex", "sl": "auto", "tl": target_lang, "q": text},
        ) as response:
            if response.status != 200:
                return ""
            data = await response.json(content_type=None)
            if isinstance(data, dict):
                result = "".join(
                    (s.get("trans") or "") for s in (data.get("sentences") or [])
                    if isinstance(s, dict)
                )
            elif isinstance(data, list) and data:
                first = data[0]
                if isinstance(first, list):
                    result = "".join(
                        str(p[0]) for p in first if isinstance(p, list) and p
                    )
                elif isinstance(first, str):
                    result = "".join(str(x) for x in data if isinstance(x, str))
                else:
                    result = ""
            else:
                result = ""
            result = (result or "").strip()
            if result:
                return html.unescape(result)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
        pass
    return ""


async def _lingva(session, text: str, target_lang: str) -> str:
    """Lingva (Google front-end) public instances."""
    for host in ("lingva.ml", "lingva.garudalinux.org", "lingva.lunar.icu"):
        try:
            url = f"https://{host}/api/v1/auto/{target_lang}/" + urllib.parse.quote(text, safe="")
            async with session.get(url) as response:
                if response.status != 200:
                    continue
                data = await response.json(content_type=None)
                result = (data.get("translation") or "").strip()
                if result:
                    return html.unescape(result)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
            continue
    return ""


async def _mymemory(session, text: str, target_lang: str) -> str:
    if len(text or "") > 450:
        # MyMemory rejects long queries; let Google/Lingva handle those.
        return ""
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
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
        pass
    return ""


async def _libretranslate(session, text: str, target_lang: str) -> str:
    for url in (
        "https://translate.fedilab.app/translate",
        "https://lt.vern.cc/translate",
        "https://translate.terraprint.co/translate",
    ):
        try:
            payload = {"q": text, "source": "auto", "target": target_lang, "format": "text"}
            async with session.post(url, json=payload) as response:
                if response.status != 200:
                    continue
                data = await response.json(content_type=None)
                result = (data.get("translatedText") or "").strip()
                if result:
                    return html.unescape(result)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
            continue
    return ""


async def _microsoft_edge(session, text: str, target_lang: str) -> str:
    """Microsoft Edge's unauthenticated translate endpoint.

    No API key, no token, and reachable from datacenter IPs (unlike the
    Google free endpoint, which started answering 429 to Render's IP).
    Body is a bare JSON string array; `from=` empty means auto-detect.
    """
    try:
        pieces = _split_text(text, 900)
        out = []
        for piece in pieces:
            async with session.post(
                "https://edge.microsoft.com/translate/translatetext",
                params={"from": "", "to": target_lang, "isEnterpriseClient": "false"},
                json=[piece],
            ) as response:
                if response.status != 200:
                    return ""
                data = await response.json(content_type=None)
                if not isinstance(data, list) or not data:
                    return ""
                item = data[0] if isinstance(data[0], dict) else {}
                translations = item.get("translations") or []
                if not translations:
                    return ""
                out.append(translations[0].get("text") or "")
        result = "".join(out).strip()
        return html.unescape(result) if result else ""
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
        return ""


async def _race_providers(session, text: str, target_lang: str) -> str:
    """Fire all providers concurrently; return the FIRST non-empty answer.
    Cancel the rest so the user never waits on the slowest provider."""
    tasks = [
        asyncio.create_task(_microsoft_edge(session, text, target_lang)),
        asyncio.create_task(_gtranslate(session, text, target_lang)),
        asyncio.create_task(_google_clients5(session, text, target_lang)),
        asyncio.create_task(_lingva(session, text, target_lang)),
        asyncio.create_task(_mymemory(session, text, target_lang)),
        asyncio.create_task(_libretranslate(session, text, target_lang)),
    ]
    try:
        pending = set(tasks)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                try:
                    result = task.result()
                except Exception:
                    result = ""
                if result:
                    for p in pending:
                        p.cancel()
                    return result
        return ""
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()


async def _translate_chunk(session, text: str, target_lang: str) -> str:
    cached = _cache_get(target_lang, text)
    if cached is not None:
        return cached
    async with _TRANSLATION_SEMAPHORE:
        result = await _race_providers(session, text, target_lang)
    if result:
        _cache_put(target_lang, text, result)
    return result


def _proxy_url():
    return (os.getenv("HTTP_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("TG_PROXY") or "").strip() or None


def _make_session(timeout, headers, proxy=None):
    """Build an aiohttp session. proxy=None → direct connection.

    We intentionally try DIRECT first: a TG_PROXY that works for Telegram
    (often an Iran-side socks5/MTProxy) can make Google/MS requests slow or
    blocked, which is exactly what broke translation after the proxy wiring
    was introduced. The proxy is only used as a fallback.
    """
    if proxy:
        try:
            if proxy.startswith(("socks5://", "socks4://")):
                from aiohttp_socks import ProxyConnector
                conn = ProxyConnector.from_url(proxy)
                return aiohttp.ClientSession(connector=conn, timeout=timeout, headers=headers)
            if proxy.startswith(("http://", "https://")):
                return aiohttp.ClientSession(timeout=timeout, headers=headers, proxy=proxy)
        except Exception as exc:
            print(f"[TRANSLATE] proxy session failed: {type(exc).__name__}: {exc}")
    return aiohttp.ClientSession(timeout=timeout, headers=headers)


async def _translate_mixed(text: str, target_lang: str) -> str:
    """Translate only the parts of a mixed-language text that are NOT already
    in the target language; neutral lines (numbers, emoji, blanks) pass through.

    This fixes the case where a message contains both English and Persian
    (e.g. «Hello ۰!»): previously a single stray Persian character flipped
    the whole detection to Persian and the English text was returned as-is.
    """
    lines = (text or "").split("\n")
    groups = []  # [[needs_translation, [lines]]]
    for line in lines:
        l = _line_lang(line)
        need = l is not None and l != target_lang
        if groups and groups[-1][0] == need:
            groups[-1][1].append(line)
        else:
            groups.append([need, [line]])

    out_parts = []
    for need, chunk_lines in groups:
        chunk = "\n".join(chunk_lines)
        if not need or not chunk.strip():
            out_parts.append(chunk)
            continue
        translated = await _translate(chunk, target_lang)
        out_parts.append(translated if translated else chunk)
    return "\n".join(out_parts)


async def _translate(text: str, target_lang: str) -> str:
    if not text or not text.strip():
        return ""
    masked, stash = _mask_emojis(text)
    chunks = _split_text(masked)
    if not chunks:
        return ""
    timeout = aiohttp.ClientTimeout(total=15, connect=6, sock_read=10)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "*/*",
    }

    async def _run(proxy):
        async with _make_session(timeout, headers, proxy) as session:
            results = await asyncio.gather(*(
                _translate_chunk(session, chunk, target_lang) for chunk in chunks
            ))
            # One retry for chunks that failed on the first pass.
            if any(not result for result in results):
                retry_idx = [i for i, r in enumerate(results) if not r]
                retried = await asyncio.gather(*(
                    _translate_chunk(session, chunks[i], target_lang) for i in retry_idx
                ))
                for i, val in zip(retry_idx, retried):
                    results[i] = val
            return results

    try:
        # Pass 1: direct — the normal path on a foreign host like Render.
        results = await _run(None)
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        print(f"[TRANSLATE] direct request failed: {type(exc).__name__}: {exc}")
        results = [""] * len(chunks)

    # Pass 2: only if direct failed completely, retry through the configured proxy.
    proxy = _proxy_url()
    if proxy and all(not r for r in results):
        print(f"[TRANSLATE] direct failed; retrying via proxy {proxy.split('@')[-1]}")
        try:
            results = await _run(proxy)
        except Exception as exc:
            print(f"[TRANSLATE] proxy request failed: {type(exc).__name__}: {exc}")

    failed = sum(1 for r in results if not r)
    if failed:
        print(f"[TRANSLATE] {failed}/{len(results)} chunk(s) failed for target={target_lang}")
    if failed and not any(results):
        return ""
    joined = "".join(r for r in results if r)
    return _restore_emojis(joined, stash)


def _to_mono(text: str) -> str:
    """Wrap in an HTML <pre> block so Telegram renders a tap-to-copy monospace block."""
    safe = (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return "<pre>" + safe + "</pre>"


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
                body = (replied.raw_text or replied.text or replied.caption or "").strip() if replied else ""
            except Exception:
                body = ""
        if not body:
            await event.edit(
                "❌ متنی برای ترجمه پیدا نشد.\n\n"
                "📖 <b>روش استفاده:</b>\n"
                f"1️⃣ تایپ مستقیم: <code>{p}ترجمه Hello World</code>\n"
                f"2️⃣ ریپلای: روی هر پیام (فارسی یا انگلیسی) ریپلای کن و بنویس <code>{p}ترجمه</code>\n\n"
                "🌐 زبان خودکار تشخیص داده می‌شود (فارسی ↔ انگلیسی).\n"
                "📋 خروجی در یک بلوک مونو ارسال می‌شود؛ با یک ضربه کپی می‌شود.\n"
                "😀 اموجی‌ها حفظ می‌شوند.",
                parse_mode="html",
            )
            return

        source = _detect_lang(body) or "fa"
        target = "en" if source == "fa" else "fa"
        label = "فارسی → انگلیسی" if target == "en" else "انگلیسی → فارسی"

        result = await _translate_mixed(body, target)
        if not result:
            await event.edit("❌ سرویس‌های ترجمه فعلاً پاسخ نمی‌دهند. کمی بعد دوباره تلاش کن.")
            return

        parts = _split_text(result, 3200)
        # Header as HTML so the direction is readable, body as monospace for tap-to-copy.
        first = f"🌐 <b>ترجمه ({label})</b>\n<blockquote>برای کپی، روی بلوک زیر ضربه بزن.</blockquote>\n{_to_mono(parts[0])}"
        try:
            await event.edit(first, parse_mode="html")
        except Exception as exc:
            print(f"[TRANSLATE] edit failed: {type(exc).__name__}: {exc}")
            try:
                await event.reply(first, parse_mode="html")
            except Exception as send_exc:
                print(f"[TRANSLATE] first part failed: {type(send_exc).__name__}: {send_exc}")
                return
        for i, part in enumerate(parts[1:], start=2):
            try:
                await event.reply(f"<b>ادامه ({i}/{len(parts)})</b>\n\n{_to_mono(part)}", parse_mode="html")
            except Exception as exc:
                print(f"[TRANSLATE] continuation failed: {type(exc).__name__}: {exc}")
                break

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}راهنمای ترجمه"))
    async def translate_help(event: events.NewMessage.Event) -> None:
        await event.edit(
            "📖 <b>راهنمای مترجم</b>\n\n"
            f"1️⃣ تایپ مستقیم: <code>{p}ترجمه Hello World</code>\n"
            f"2️⃣ ریپلای: روی هر پیام (فارسی یا انگلیسی) ریپلای کن و بنویس <code>{p}ترجمه</code>\n\n"
            "🌐 زبان خودکار تشخیص داده می‌شود (فارسی ↔ انگلیسی).\n"
            "🔀 متن‌های ترکیبی: قسمت‌هایی که به زبان مقصد نیستند ترجمه می‌شوند و بقیه دست‌نخورده می‌مانند.\n"
            "📋 خروجی در یک بلوک مونو ارسال می‌شود؛ با یک ضربه کپی می‌شود.\n"
            "😀 اموجی‌ها حفظ می‌شوند.\n"
            "⏱ سرعت ترجمه بهینه شده است.",
            parse_mode="html",
        )
