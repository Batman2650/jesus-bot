"""Ocean auto-player plugin.

What it does
------------
- Sends timed commands to the Ocean game bot in the user's target chat:
  هاپ، جق، گردونه، ماموریت، حقوق، رابطه، برداشت درآمد کل، پرداخت اتوماتیک مالیات
- Auto-clicks claim/confirm inline buttons on Ocean bot replies in that chat.
- State is stored in the DB (ocean_active / ocean_enabled / ocean_target_*) so the
  management panel can turn it on/off without talking to the userbot directly.
- A background sync loop (every 10s) reconciles DB state → live tasks.

Commands (from the userbot side):
- `.تنظیم مقصد اوشن` — set the current chat as the target
- `.اوشن روشن` / `.اوشن خاموش` — master switch
- `.اوشن وضعیت` — short status report
"""
import asyncio
import random
import re

from telethon import events

from selfbot.config import config


def log(*a):
    print("[OCEAN]", *a)


OCEAN_TASKS = {}   # (uid, task_name) -> asyncio.Task

# Task registry: name -> {cmd, cd (seconds), label, emoji}
TASKS = {
    "hap":      {"cmd": "هاپ",              "cd": 180,   "label": "هاپ هاپ",       "emoji": "🐇"},
    "jaq":      {"cmd": "جق",               "cd": 3600,  "label": "جق",            "emoji": "💵"},
    "wheel":    {"cmd": "گردونه",           "cd": 86400, "label": "گردونه",        "emoji": "🎡"},
    "mission":  {"cmd": "ماموریت",          "cd": 43200, "label": "ماموریت",       "emoji": "📋"},
    "salary":   {"cmd": "حقوق",             "cd": 21600, "label": "حقوق",          "emoji": "💼"},
    "relation": {"cmd": "رابطه",            "cd": 3600,  "label": "رابطه",         "emoji": "❤️"},
    "income":   {"cmd": "برداشت درآمد کل",  "cd": 18000, "label": "برداشت درآمد", "emoji": "💰"},
    "tax":      {"cmd": "پرداخت اتوماتیک مالیات", "cd": 7200, "label": "پرداخت خودکار مالیات", "emoji": "🧾"},
}

TASK_ORDER = ["hap", "jaq", "wheel", "mission", "salary", "relation", "income", "tax"]

# Buttons that look like claims/confirmations
_CLAIM_RE = re.compile(
    r"(دریافت|جمع|تایید|تأیید|ثبت|برداشت|claim|get|collect|ok|yes|ادامه|تکمیل)",
    re.IGNORECASE,
)


# ───────────────────────────── task runner ─────────────────────────────
async def _task_loop(client, uid, task_name, chat_id, start_immediate):
    cfg = TASKS[task_name]
    cd = int(cfg["cd"])
    loop = asyncio.get_event_loop()
    next_time = loop.time() if start_immediate else loop.time() + cd
    log(f"start uid={uid} task={task_name} chat={chat_id} cd={cd}s")
    while True:
        try:
            delay = next_time - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            while not client.is_connected():
                await asyncio.sleep(3)
            # Re-check DB (user may have toggled it off)
            from bot.database import get_ocean_active, get_ocean_enabled
            if not await get_ocean_active(uid):
                log(f"master off; stop uid={uid} task={task_name}")
                break
            enabled = await get_ocean_enabled(uid)
            if task_name not in enabled:
                log(f"task disabled; stop uid={uid} task={task_name}")
                break
            # Human-like jitter before sending
            await asyncio.sleep(random.uniform(0.8, 2.2))
            try:
                await client.send_message(int(chat_id), cfg["cmd"])
                log(f"sent {cfg['cmd']!r} → {chat_id}")
            except Exception as e:
                log(f"send failed: {type(e).__name__}: {e}")
            next_time = loop.time() + cd
        except asyncio.CancelledError:
            log(f"cancelled uid={uid} task={task_name}")
            break
        except Exception as e:
            log(f"loop error uid={uid} task={task_name}: {type(e).__name__}: {e}")
            next_time = loop.time() + cd


async def _start_task(client, uid, task_name, chat_id, immediate=False):
    key = (uid, task_name)
    old = OCEAN_TASKS.get(key)
    if old and not old.done():
        return
    OCEAN_TASKS[key] = asyncio.create_task(
        _task_loop(client, uid, task_name, chat_id, immediate)
    )


def _stop_task(uid, task_name):
    key = (uid, task_name)
    t = OCEAN_TASKS.pop(key, None)
    if t and not t.done():
        t.cancel()


# ───────────────────────────── state sync ─────────────────────────────
async def _state_sync_loop(client):
    """Every 10s, reconcile DB state with running tasks."""
    await asyncio.sleep(3)  # give the userbot a moment to connect
    while True:
        try:
            from bot.database import (
                get_all_ocean_active_users, get_ocean_enabled, get_ocean_target,
            )
            me = await client.get_me()
            users = await get_all_ocean_active_users()
            active_uids = {row["user_id"] for row in users}
            # Start/refresh tasks for me
            if me.id in active_uids:
                target = await get_ocean_target(me.id)
                enabled = set(await get_ocean_enabled(me.id))
                if target and target.get("chat_id"):
                    chat_id = target["chat_id"]
                    for name in TASK_ORDER:
                        if name in enabled and name in TASKS:
                            if (me.id, name) not in OCEAN_TASKS or OCEAN_TASKS[(me.id, name)].done():
                                await _start_task(client, me.id, name, chat_id, immediate=False)
                    # Stop tasks no longer enabled
                    for key in list(OCEAN_TASKS.keys()):
                        u, t = key
                        if u == me.id and t not in enabled:
                            _stop_task(u, t)
            # Master off → stop everything for me
            if me.id not in active_uids:
                for key in list(OCEAN_TASKS.keys()):
                    u, t = key
                    if u == me.id:
                        _stop_task(u, t)
        except Exception as e:
            log(f"state sync error: {type(e).__name__}: {e}")
        await asyncio.sleep(10)


# ───────────────────────────── plugin entry ─────────────────────────────
def register(client) -> None:
    p = re.escape(config.PREFIX)
    _seen = set()
    _clicked = set()

    # ── Auto-click claim buttons on incoming Ocean bot messages ──
    @client.on(events.NewMessage(incoming=True))
    async def _on_ocean_reply(event: events.NewMessage.Event) -> None:
        try:
            markup = getattr(event.message, "reply_markup", None)
            if not markup:
                return
            rows = getattr(markup, "rows", None) or []
            if not rows:
                return
            # Only in the target chat and only from bots
            me = await client.get_me()
            from bot.database import get_ocean_active, get_ocean_target
            if not await get_ocean_active(me.id):
                return
            target = await get_ocean_target(me.id)
            if not target:
                return
            try:
                tgt_id = int(target["chat_id"])
            except Exception:
                return
            if int(event.chat_id) != tgt_id:
                return
            sender = None
            try:
                sender = await event.get_sender()
            except Exception:
                pass
            if not sender or not getattr(sender, "bot", False):
                return
            key = (tgt_id, event.message.id)
            if key in _clicked:
                return
            for ri, row in enumerate(rows):
                for ci, btn in enumerate(row):
                    txt = getattr(btn, "text", "") or ""
                    if _CLAIM_RE.search(txt):
                        try:
                            await event.message.click(ri, ci, timeout=15)
                            _clicked.add(key)
                            if len(_clicked) > 2000:
                                _clicked.clear()
                            log(f"clicked {txt!r} in msg={event.message.id}")
                            return
                        except Exception as e:
                            log(f"click failed {txt!r}: {type(e).__name__}: {e}")
        except Exception as e:
            log(f"incoming handler: {type(e).__name__}: {e}")

    # ── Commands ──
    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}تنظیم مقصد اوشن$"))
    async def _set_target(event):
        me = await client.get_me()
        chat = await event.get_chat()
        title = getattr(chat, "title", None) or "چت خصوصی"
        from bot.database import set_ocean_target
        await set_ocean_target(me.id, event.chat_id, title)
        await event.edit(f"✅ مقصد اوشن روی **{title}** تنظیم شد.")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}اوشن روشن$"))
    async def _on(event):
        me = await client.get_me()
        from bot.database import get_ocean_target, set_ocean_active
        target = await get_ocean_target(me.id)
        if not target:
            await event.edit("⚠️ اول با `.تنظیم مقصد اوشن` چت مقصد رو مشخص کن.")
            return
        await set_ocean_active(me.id, 1)
        await event.edit("✅ اوشن روشن شد؛ تسک‌های فعال به‌صورت خودکار شروع می‌شن.")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}اوشن خاموش$"))
    async def _off(event):
        me = await client.get_me()
        from bot.database import set_ocean_active
        await set_ocean_active(me.id, 0)
        for key in list(OCEAN_TASKS.keys()):
            u, t = key
            if u == me.id:
                _stop_task(u, t)
        await event.edit("🛑 اوشن خاموش شد.")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}اوشن وضعیت$"))
    async def _status(event):
        me = await client.get_me()
        from bot.database import get_ocean_active, get_ocean_enabled, get_ocean_target
        active = await get_ocean_active(me.id)
        enabled = set(await get_ocean_enabled(me.id))
        target = await get_ocean_target(me.id)
        tgt = target["chat_title"] if target else "تنظیم نشده"
        running = sum(1 for (u, _t), task in OCEAN_TASKS.items() if u == me.id and not task.done())
        lines = [
            "🌊 **اوشن — وضعیت**",
            f"🔌 کل: {'🟢 روشن' if active else '🔴 خاموش'}",
            f"📍 مقصد: {tgt}",
            f"🚀 تسک‌های در حال اجرا: **{running}**",
            "",
            "**تسک‌ها:**",
        ]
        for name in TASK_ORDER:
            cfg = TASKS[name]
            mark = "🟢" if name in enabled else "🔴"
            lines.append(f"{cfg['emoji']} {cfg['label']}: {mark}")
        await event.edit("\n".join(lines))

    # Start the state-sync background loop
    asyncio.create_task(_state_sync_loop(client))
    log("plugin registered")
