"""Anti-Rip / Dead Man's Switch (Emergency Spam Pause) — v2.

Per-user toggle + adaptive AI-based cooldown + Saved Messages notifications.

How it works
------------
1. Each user can independently enable/disable Anti-Rip (stored in
   `user_config.anti_rip_enabled`). Disabled → no detection, no silent mode.
2. While enabled, `install_flood_watcher(client, uid)` wraps `client.__call__`
   and records FloodWait/PeerFlood/SpamBlock errors in a sliding window.
3. When the error volume + burst pattern exceeds an adaptive threshold, the
   user's selfbot enters Silent Mode:
     - every background loop checks `is_quiet(uid)` and sleeps
     - manager_loop skips restoring tasks while quiet
     - `_watch_client` pauses the socket until the deadline
4. **Adaptive cooldown** (the "AI" part): duration is NOT constant. It is a
   risk score computed from error count, burst rate and recent history:
       low      → 5 min
       medium   → 15 min
       high     → 30 min
       critical → 60 min  (hard cap)
   If new errors arrive while already quiet, the timer is EXTENDED (not reset)
   by the risk-appropriate amount, capped at 60 min from now.
5. When Silent Mode begins, a message with premium emoji is sent to the
   user's Saved Messages with start date/time (Shamsi + Miladi + clock),
   duration, and expected release date/time.
6. When Silent Mode ends (deadline passes), a "you're free" message is sent
   and all processes resume automatically (loops wake up, manager restores tasks).
"""
import asyncio
import logging
import time
from collections import deque
from datetime import datetime

import pytz

log = logging.getLogger("bot.anti_rip")

# ── Tunables ────────────────────────────────────────────────────────────
_WINDOW_SECONDS = 90          # sliding window for error counting
_MIN_ERRORS_TO_TRIGGER = 3    # below this, no silent mode (avoid false positives)
_MAX_QUIET_MIN = 60           # hard cap requested by the user

# Risk → cooldown minutes (adaptive AI table)
_RISK_COOLDOWN_MIN = {
    "low": 5,
    "medium": 15,
    "high": 30,
    "critical": 60,
}

_FLOOD_TOKENS = (
    "flood", "floodwait", "peerflood", "slowmode",
    "spamblock", "spam_block", "userspam",
)

# Per-user state
_FLOOD_TS: dict[int, deque] = {}
_QUIET_UNTIL: dict[int, float] = {}
_QUIET_STARTED: dict[int, float] = {}
_QUIET_REASON: dict[int, str] = {}
_WATCHED: set[int] = set()
_RELEASE_NOTIFIED: set[int] = set()


# ── Helpers ─────────────────────────────────────────────────────────────
def _looks_like_flood(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if any(tok in name for tok in _FLOOD_TOKENS):
        return True
    if "wait" in msg and any(ch.isdigit() for ch in msg):
        return True
    return False


def _now_fa():
    """Return (shamsi_date, miladi_date, clock) for Asia/Tehran."""
    try:
        now = datetime.now(pytz.timezone("Asia/Tehran"))
        miladi = now.strftime("%Y/%m/%d")
        clock = now.strftime("%H:%M:%S")
        try:
            from persiantools.jdatetime import JalaliDate
            shamsi = JalaliDate(now).strftime("%Y/%m/%d")
        except Exception:
            shamsi = miladi
        return shamsi, miladi, clock
    except Exception:
        return "—", "—", "—"


def _fmt_duration(minutes: int) -> str:
    minutes = int(minutes)
    if minutes >= 60:
        h, m = divmod(minutes, 60)
        return f"{h} ساعت" + (f" و {m} دقیقه" if m else "")
    return f"{minutes} دقیقه"


async def is_enabled(uid: int) -> bool:
    """Per-user toggle. Default True for existing users."""
    try:
        from bot.database import get_anti_rip_enabled
        return bool(await get_anti_rip_enabled(uid))
    except Exception:
        return True


# ── Public state queries ────────────────────────────────────────────────
def is_quiet(uid: int) -> bool:
    until = _QUIET_UNTIL.get(int(uid) if uid else 0, 0.0)
    if until and until > time.time():
        return True
    if until:
        _QUIET_UNTIL.pop(int(uid), None)
    return False


def quiet_remaining(uid: int) -> int:
    until = _QUIET_UNTIL.get(int(uid) if uid else 0, 0.0)
    return max(0, int(until - time.time()))


def quiet_until_ts(uid: int) -> float:
    return float(_QUIET_UNTIL.get(int(uid) if uid else 0, 0.0))


def any_quiet() -> bool:
    now = time.time()
    for u, ts in list(_QUIET_UNTIL.items()):
        if ts > now:
            return True
        _QUIET_UNTIL.pop(u, None)
    return False


# ── Risk scoring (the "AI" part) ────────────────────────────────────────
def _compute_risk(uid: int) -> tuple[str, int]:
    """Return (risk_level, cooldown_minutes) based on recent flood history."""
    now = time.time()
    dq = _FLOOD_TS.get(int(uid))
    if not dq:
        return "low", _RISK_COOLDOWN_MIN["low"]
    # Prune
    cutoff = now - _WINDOW_SECONDS
    while dq and dq[0] < cutoff:
        dq.popleft()
    n = len(dq)
    if n == 0:
        return "low", _RISK_COOLDOWN_MIN["low"]
    # Burstiness: how many in the last 15 seconds
    recent = sum(1 for ts in dq if ts > now - 15)
    # Score = total errors + burst bonus
    score = n + recent * 2
    if score >= 12:
        level = "critical"
    elif score >= 7:
        level = "high"
    elif score >= 4:
        level = "medium"
    else:
        level = "low"
    return level, _RISK_COOLDOWN_MIN[level]


# ── Enter / exit Silent Mode ────────────────────────────────────────────
async def enter_quiet(uid: int, minutes: int | None = None,
                      reason: str = "flood", notify: bool = True) -> int:
    """Enter (or extend) Silent Mode. Returns the total remaining minutes."""
    uid = int(uid)
    if not await is_enabled(uid):
        log.debug(f"[ANTI-RIP] skip enter for {uid}: disabled by user")
        return 0
    now = time.time()
    existing_until = _QUIET_UNTIL.get(uid, 0.0)
    already_quiet = existing_until > now

    if minutes is None:
        level, minutes = _compute_risk(uid)
        reason = f"auto:{level}" if reason == "flood" else reason
    minutes = max(1, min(_MAX_QUIET_MIN, int(minutes)))
    new_until = now + minutes * 60

    if already_quiet:
        # EXTEND rather than reset — the user must truly be safe.
        new_until = max(existing_until, new_until)
        # Hard cap 60 min from now
        new_until = min(new_until, now + _MAX_QUIET_MIN * 60)
    else:
        _QUIET_STARTED[uid] = now
        _RELEASE_NOTIFIED.discard(uid)

    _QUIET_UNTIL[uid] = new_until
    _QUIET_REASON[uid] = reason
    total_rem_min = max(1, int((new_until - now) / 60))
    log.warning(
        f"[ANTI-RIP] Silent Mode {'EXTENDED' if already_quiet else 'ON'} for {uid} "
        f"→ {total_rem_min}m (reason={reason})"
    )
    try:
        from bot.database import set_quiet_until
        await set_quiet_until(uid, new_until)
    except Exception as e:
        log.debug(f"[ANTI-RIP] persist quiet_until failed: {e}")
    if notify:
        try:
            await _notify_silent_start(uid, new_until, total_rem_min, reason, extended=already_quiet)
        except Exception as e:
            log.debug(f"[ANTI-RIP] notify start failed: {e}")
    return total_rem_min


async def exit_quiet(uid: int, notify: bool = True) -> None:
    uid = int(uid)
    was_quiet = is_quiet(uid)
    _QUIET_UNTIL.pop(uid, None)
    _QUIET_REASON.pop(uid, None)
    try:
        from bot.database import set_quiet_until
        await set_quiet_until(uid, 0)
    except Exception:
        pass
    log.info(f"[ANTI-RIP] Silent Mode OFF for {uid}")
    if was_quiet and notify:
        try:
            await _notify_released(uid)
        except Exception as e:
            log.debug(f"[ANTI-RIP] notify release failed: {e}")


async def load_persisted_quiet() -> None:
    try:
        from bot.database import get_all_quiet_users
        rows = await get_all_quiet_users()
        now = time.time()
        for r in rows or []:
            uid = int(r["user_id"])
            until = float(r["quiet_until"] or 0)
            if until > now:
                _QUIET_UNTIL[uid] = until
                _QUIET_STARTED.setdefault(uid, now)
    except Exception as e:
        log.debug(f"[ANTI-RIP] load_persisted_quiet skipped: {e}")


# ── Notifications (Saved Messages, premium emoji) ───────────────────────
def _tg_emoji(key: str, fallback: str = "✨") -> str:
    try:
        from bot.premium_emoji import tg as _tg
        return _tg(key, fallback=fallback, text=fallback) or fallback
    except Exception:
        return fallback


async def _send_saved(client, text: str) -> None:
    try:
        await client.send_message("me", text, parse_mode="html")
    except Exception as e:
        log.debug(f"[ANTI-RIP] send to Saved Messages failed: {e}")


async def _notify_silent_start(uid: int, until_ts: float, total_min: int,
                               reason: str, extended: bool = False) -> None:
    try:
        from selfbot.manager import ACTIVE_CLIENTS as _AC
    except Exception:
        return
    client = _AC.get(int(uid))
    if not client:
        return
    shamsi_s, miladi_s, clock_s = _now_fa()
    rel = datetime.fromtimestamp(until_ts, tz=pytz.timezone("Asia/Tehran"))
    rel_miladi = rel.strftime("%Y/%m/%d")
    rel_clock = rel.strftime("%H:%M:%S")
    try:
        from persiantools.jdatetime import JalaliDate
        rel_shamsi = JalaliDate(rel).strftime("%Y/%m/%d")
    except Exception:
        rel_shamsi = rel_miladi

    e_shield = _tg_emoji("shield", "🛑")
    e_clock = _tg_emoji("clock", "⏱")
    e_cal = _tg_emoji("calendar", "📅")
    e_lock = _tg_emoji("lock", "🔒")
    e_unlock = _tg_emoji("unlock", "🔓")
    e_spark = _tg_emoji("sparkles", "✨")

    title = "حالت سایلنت تمدید شد" if extended else "حالت سایلنت فعال شد"
    text = (
        "╭──────────────────────────────╮\n"
        f"   {e_shield}  <b><i>Anti-Rip | {title}</i></b>  {e_shield}\n"
        "╰──────────────────────────────╯\n\n"
        "<blockquote>"
        f"{e_lock} <b>وضعیت:</b> همه‌ی فرایندهای سلف‌بات موقتاً متوقف شدند.\n"
        f"{e_clock} <b>زمان شروع سکوت:</b> <code>{clock_s}</code>\n"
        f"{e_cal} <b>تاریخ شروع:</b> شمسی <code>{shamsi_s}</code> | میلادی <code>{miladi_s}</code>\n"
        f"{e_clock} <b>مدت سکوت:</b> <b>{_fmt_duration(total_min)}</b>\n"
        f"{e_unlock} <b>زمان رفع محدودیت:</b> <code>{rel_clock}</code>\n"
        f"{e_cal} <b>تاریخ رفع محدودیت:</b> شمسی <code>{rel_shamsi}</code> | میلادی <code>{rel_miladi}</code>\n"
        "</blockquote>\n\n"
        f"<blockquote>دلیل: <code>{reason}</code>\n"
        f"پس از پایان این مدت، همه‌ی فرایندها به‌صورت خودکار از سر گرفته می‌شوند.\n"
        f"برای خاموش کردن دستی: <code>.پنیک خاموش</code></blockquote>\n\n"
        f"<blockquote expandable>{e_spark} <i>Jesus Self • Anti-Rip</i></blockquote>"
    )
    await _send_saved(client, text)


async def _notify_released(uid: int) -> None:
    try:
        from selfbot.manager import ACTIVE_CLIENTS as _AC
    except Exception:
        return
    client = _AC.get(int(uid))
    if not client:
        return
    shamsi_s, miladi_s, clock_s = _now_fa()
    e_unlock = _tg_emoji("unlock", "🔓")
    e_spark = _tg_emoji("sparkles", "✨")
    e_check = _tg_emoji("check", "✅")
    text = (
        "╭──────────────────────────────╮\n"
        f"   {e_unlock}  <b><i>Anti-Rip | آزاد شدی</i></b>  {e_unlock}\n"
        "╰──────────────────────────────╯\n\n"
        "<blockquote>"
        f"{e_check} <b>وضعیت:</b> حالت سایلنت پایان یافت.\n"
        f"{e_spark} <b>همه‌ی فرایندها از سر گرفته شدند.</b>\n"
        f"⏱ <b>زمان آزادسازی:</b> <code>{clock_s}</code>\n"
        f"📅 <b>تاریخ:</b> شمسی <code>{shamsi_s}</code> | میلادی <code>{miladi_s}</code>\n"
        "</blockquote>\n\n"
        f"<blockquote expandable>{e_spark} <i>Jesus Self • Anti-Rip</i></blockquote>"
    )
    await _send_saved(client, text)


async def check_release(uid: int) -> None:
    """Called by loops when they notice the quiet deadline passed."""
    uid = int(uid)
    if uid in _RELEASE_NOTIFIED:
        return
    if _QUIET_UNTIL.get(uid, 0) and _QUIET_UNTIL[uid] <= time.time():
        _RELEASE_NOTIFIED.add(uid)
        await exit_quiet(uid, notify=True)
        try:
            from bot.database import set_quiet_until
            await set_quiet_until(uid, 0)
        except Exception:
            pass


# ── Flood detection ─────────────────────────────────────────────────────
def _record_flood(uid: int) -> None:
    """Record a flood error and auto-enter Silent Mode if risk is high enough."""
    now = time.time()
    dq = _FLOOD_TS.setdefault(int(uid), deque())
    dq.append(now)
    cutoff = now - _WINDOW_SECONDS
    while dq and dq[0] < cutoff:
        dq.popleft()
    n = len(dq)
    if n < _MIN_ERRORS_TO_TRIGGER:
        return
    level, cooldown = _compute_risk(uid)
    if level == "low" and n < 4:
        return
    try:
        asyncio.get_running_loop().create_task(
            enter_quiet(uid, cooldown, reason=f"flood x{n} ({level})")
        )
    except Exception:
        pass


def install_flood_watcher(client, uid: int) -> bool:
    """Wrap `client.__call__` to detect flood errors. Safe to call twice."""
    if uid in _WATCHED:
        return False
    _WATCHED.add(int(uid))
    _orig = client.__call__

    class _Wrap:
        def __init__(self, inner, u):
            self._inner = inner
            self._u = int(u)

        async def __call__(self, request, *args, **kwargs):
            try:
                return await self._inner(request, *args, **kwargs)
            except Exception as exc:
                try:
                    if _looks_like_flood(exc):
                        _record_flood(self._u)
                except Exception:
                    pass
                raise

    try:
        client.__call__ = _Wrap(_orig, uid)  # type: ignore[assignment]
        log.info(f"[ANTI-RIP] flood watcher installed for uid={uid}")
        return True
    except Exception as e:
        _WATCHED.discard(int(uid))
        log.warning(f"[ANTI-RIP] watcher install failed for {uid}: {e}")
        return False
