"""Web Watch (دیده‌بان وب) — scheduled AI-powered web summaries.

Commands (prefix from config, default '.'):
  .دیده‌بان اضافه <HH:MM> <متن>   → schedule a daily task (24h time, Tehran)
  .دیده‌بان لیست                  → list tasks
  .دیده‌بان حذف <id>              → delete a task
  .دیده‌بان تست <متن>             → run one task immediately (for testing)

At each scheduled time, the plugin runs the AI web research pipeline
(selfbot.plugins.jesus_ai._web_search + get_ai_response) and sends the
summary to the chat where the task was created.

State is kept in-memory per owner (uid) and persisted to
<downloads>/web_watch.json so it survives restarts.
"""
import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.web_watch")

_STATE_PATH = Path(config.DOWNLOAD_DIR) / "web_watch.json"
_TASKS = {}  # uid -> [ {id, hh, mm, text, chat_id, last_run_date} ]
_LOOP_STARTED = False


def _load():
    global _TASKS
    try:
        if _STATE_PATH.exists():
            with open(_STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            _TASKS = {int(k): v for k, v in (data or {}).items()}
    except Exception as e:
        log.warning(f"[web_watch] load failed: {e}")
        _TASKS = {}


def _save():
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(_TASKS, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning(f"[web_watch] save failed: {e}")


def _next_id(uid):
    tasks = _TASKS.get(uid) or []
    return (max((t.get("id", 0) for t in tasks), default=0) + 1)


async def _run_task(client, uid, task):
    """Run a single watch task: web search + AI summary → send to chat."""
    text = (task.get("text") or "").strip()
    if not text:
        return
    chat_id = task.get("chat_id")
    try:
        from selfbot.plugins import jesus_ai as _jai
        web = ""
        try:
            web = await _jai._web_search(text)
        except Exception as e:
            log.warning(f"[web_watch] web_search failed: {e}")
        prompt = (
            f"[دیده‌بان وب — خلاصهٔ دقیق و به‌روز]\n"
            f"موضوع: {text}\n\n"
            f"نتایج زنده از وب:\n{web}\n\n"
            "بر اساس نتایج بالا، یک خلاصهٔ کوتاه، دقیق و کاربردی به فارسی بنویس. "
            "اگر عدد/قیمت/خبر جدیدی هست، مستقیم بگو. لینک منبع را در انتها اضافه کن."
        )
        resp = await _jai.get_ai_response(prompt)
    except Exception as e:
        log.warning(f"[web_watch] AI failed: {e}")
        resp = f"⚠️ دیده‌بان «{text}» اجرا شد ولی خطا داد: {e}"
    if not resp:
        resp = f"⚠️ دیده‌بان «{text}»: نتیجه‌ای پیدا نشد."
    try:
        await client.send_message(chat_id, f"🔔 <b>دیده‌بان وب</b>\n\n{resp}", parse_mode="html")
    except Exception as e:
        log.warning(f"[web_watch] send failed: {e}")


async def _watch_loop(client):
    """Background loop: check every 30s for due tasks (Tehran time)."""
    global _LOOP_STARTED
    if _LOOP_STARTED:
        return
    _LOOP_STARTED = True
    try:
        import pytz
        tz = pytz.timezone("Asia/Tehran")
    except Exception:
        tz = None
    while True:
        try:
            await asyncio.sleep(30)
            now = datetime.now(tz) if tz else datetime.now()
            today = now.strftime("%Y-%m-%d")
            hh, mm = now.hour, now.minute
            for uid, tasks in list(_TASKS.items()):
                for task in list(tasks):
                    try:
                        if task.get("hh") != hh or task.get("mm") != mm:
                            continue
                        if task.get("last_run_date") == today:
                            continue
                        task["last_run_date"] = today
                        _save()
                        asyncio.create_task(_run_task(client, uid, task))
                    except Exception as e:
                        log.warning(f"[web_watch] task error: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"[web_watch] loop error: {e}")


def register(client) -> None:
    p = config.PREFIX or "."
    ep = re.escape(p)
    _load()
    try:
        asyncio.get_event_loop().create_task(_watch_loop(client))
    except Exception:
        pass

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}دیده‌بان\s+اضافه\s+(\d{{1,2}}):(\d{{2}})\s+(.+)$"))
    async def cmd_watch_add(event):
        uid = event.sender_id
        hh = int(event.pattern_match.group(1))
        mm = int(event.pattern_match.group(2))
        text = (event.pattern_match.group(3) or "").strip()
        if not (0 <= hh < 24 and 0 <= mm < 60) or not text:
            await event.edit("❌ فرمت: <code>.دیده‌بان اضافه 09:00 قیمت دلار</code>", parse_mode="html")
            return
        tasks = _TASKS.setdefault(uid, [])
        tid = _next_id(uid)
        tasks.append({
            "id": tid, "hh": hh, "mm": mm, "text": text,
            "chat_id": event.chat_id, "last_run_date": None,
        })
        _save()
        await event.edit(
            f"✅ دیده‌بان #{tid} ثبت شد: هر روز ساعت <code>{hh:02d}:{mm:02d}</code> دربارهٔ «{text}» خلاصه می‌فرستم.",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}دیده‌بان\s+لیست$"))
    async def cmd_watch_list(event):
        uid = event.sender_id
        tasks = _TASKS.get(uid) or []
        if not tasks:
            await event.edit("📭 هیچ دیده‌بانی ثبت نشده. با <code>.دیده‌بان اضافه 09:00 قیمت دلار</code> بساز.", parse_mode="html")
            return
        lines = ["🔔 <b>دیده‌بان‌های وب:</b>\n"]
        for t in tasks:
            lines.append(f"#{t['id']} — <code>{t['hh']:02d}:{t['mm']:02d}</code> — {t['text']}")
        await event.edit("\n".join(lines), parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}دیده‌بان\s+حذف\s+(\d+)$"))
    async def cmd_watch_del(event):
        uid = event.sender_id
        tid = int(event.pattern_match.group(1))
        tasks = _TASKS.get(uid) or []
        new_tasks = [t for t in tasks if t.get("id") != tid]
        if len(new_tasks) == len(tasks):
            await event.edit(f"❌ دیده‌بان #{tid} پیدا نشد.")
            return
        _TASKS[uid] = new_tasks
        _save()
        await event.edit(f"🗑 دیده‌بان #{tid} حذف شد.")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{ep}دیده‌بان\s+تست\s+(.+)$"))
    async def cmd_watch_test(event):
        uid = event.sender_id
        text = (event.pattern_match.group(1) or "").strip()
        if not text:
            await event.edit("❌ متنی برای تست بده.")
            return
        await event.edit("🔍 در حال اجرای دیده‌بان تستی ...")
        task = {"text": text, "chat_id": event.chat_id}
        try:
            await _run_task(client, uid, task)
            await event.edit("✅ دیده‌بان تستی اجرا شد.")
        except Exception as e:
            await event.edit(f"❌ خطا: {e}")
