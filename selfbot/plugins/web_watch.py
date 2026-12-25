"""دیده‌بان وب (Web Watch) — on-demand AI web research.

Commands (prefix from config, default '.'):
  .دیده بان <موضوع>          → research the topic now (full info)
  .دیده بان تاریخ <تاریخ>    → research a specific date (e.g. 20 آذر 1405)
  .دیده بان درباره <موضوع>   → alias for the first form

Examples:
  .دیده بان قیمت دلار
  .دیده بان مطرح‌ترین اخبار امروز
  .دیده بان تاریخ 20 آذر 1405
"""
import logging
import re

from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.web_watch")
SIG = "📰 Jesus Self | دیده‌بان وب"


def _is_date_like(text: str) -> bool:
    """Heuristic: does the text look like a Persian/Jalali/Gregorian date?"""
    t = (text or "").strip()
    if not t:
        return False
    # Persian month names
    months = (
        "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
        "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
        "ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن",
        "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر",
    )
    if any(m in t for m in months):
        return True
    # Numeric dates: 2025-12-20, 1405/09/20, 20/09/1405
    if re.search(r"\d{4}[/\-]\d{1,2}[/\-]\d{1,2}", t):
        return True
    if re.search(r"\d{1,2}[/\-]\d{1,2}[/\-]\d{4}", t):
        return True
    return False


async def _research_and_reply(client, event, topic: str, date_hint: str = ""):
    """Run web research + AI summary and reply with a clear, accurate answer."""
    await event.edit("🔍 در حال جستجو در وب ...")
    try:
        from selfbot.plugins import jesus_ai as _jai
        # Build query: include date hint if provided
        query = topic.strip()
        if date_hint:
            query = f"{query} {date_hint}".strip()

        # Gather web context (multi-source)
        try:
            web = await _jai._web_search(query)
        except Exception as e:
            log.warning(f"[web_watch] _web_search failed: {e}")
            web = ""

        # Build a strict prompt asking for full, accurate info + news grouping
        _date_block = f"\nتاریخ مورد نظر: {date_hint}\n" if date_hint else ""
        prompt = (
            "[دیده‌بان وب — گزارش کامل و دقیق]\n"
            f"موضوع: {topic}{_date_block}\n\n"
            f"نتایج زنده از وب (منبع حقیقت):\n{web}\n\n"
            "قوانین:\n"
            "- فقط بر اساس نتایج وب بالا جواب بده. اگر اطلاعات کافی نبود، صادقانه بگو «اطلاعات کافی پیدا نشد».\n"
            "- اگر دربارهٔ اخبار است: اخبار مطرح را در دسته‌های جداگانه (سیاسی، اقتصادی، فناوری، ورزشی، ...) مرتب کن.\n"
            "- اگر دربارهٔ تاریخ است: اطلاعات همان تاریخ (رویدادها، اخبار آن روز) را کامل بنویس.\n"
            "- تاریخ شمسی/میلادی را دقیق تبدیل کن و مطمئن باش.\n"
            "- لینک منابع را در انتها اضافه کن (حداکثر ۳ لینک).\n"
            "- به فارسی روان و تمیز بنویس.\n"
        )
        resp = await _jai.get_ai_response(prompt)
        if not resp:
            resp = "❌ متأسفانه اطلاعاتی پیدا نشد."
        try:
            from selfbot.plugins.jesus_ai import _clean_response
            resp = _clean_response(resp)
        except Exception:
            pass
        text = f"📰 <b>گزارش دیده‌بان وب</b>\n\n{resp}\n\n<i>{SIG}</i>"
        if len(text) > 4000:
            text = text[:4000] + "..."
        try:
            await event.edit(text, parse_mode="html", link_preview=False)
        except Exception:
            try:
                await event.edit(resp)
            except Exception:
                pass
    except Exception as e:
        log.exception(f"[web_watch] research failed: {e}")
        try:
            await event.edit(f"❌ خطا در دیده‌بان: <code>{e}</code>", parse_mode="html")
        except Exception:
            pass


def register(client) -> None:
    p = config.PREFIX or "."
    ep = re.escape(p)

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}دیده\s*بان\s+(.+)$"))
    async def cmd_watch(event):
        arg = (event.pattern_match.group(1) or "").strip()
        if not arg:
            await event.edit(
                "⚠️ فرمت:\n"
                "<code>.دیده بان <موضوع></code>\n"
                "<code>.دیده بان تاریخ 20 آذر 1405</code>",
                parse_mode="html",
            )
            return

        # Handle explicit date form: .دیده بان تاریخ <...>
        m = re.match(r"^تاریخ\s+(.+)$", arg)
        if m:
            date_hint = m.group(1).strip()
            await _research_and_reply(client, event, "رویدادها و اخبار این تاریخ", date_hint)
            return

        # If the whole arg looks like a date, treat as date research
        if _is_date_like(arg):
            await _research_and_reply(client, event, "رویدادها و اخبار این تاریخ", arg)
            return

        # Alias: .دیده بان درباره <topic>
        m2 = re.match(r"^درباره\s+(.+)$", arg)
        if m2:
            await _research_and_reply(client, event, m2.group(1).strip())
            return

        # Default: research the topic
        await _research_and_reply(client, event, arg)
