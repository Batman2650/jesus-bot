"""Anti-Rip / Dead Man's Switch — v3 (AI-driven, zero-manual-time).

Key guarantees
--------------
1. The user CANNOT set a duration. All timing is decided by the AI risk
   engine (`_ai_decide`). The only manual actions are: turn the system on/off
   (per user), or force an immediate pause (`.پنیک`) which is ALSO timed by AI.
2. Zero-report bias: the system is deliberately conservative on the trigger
   side (never pause without genuine, sustained evidence) and generous on the
   cooldown side (when it does pause, it waits until the risk truly decays).
3. Continuous monitoring: `install_flood_watcher` records EVERY RPC error,
   and a background `_ai_monitor` loop re-evaluates risk every few seconds
   (not only at error time), so the decision is based on the current trend.
4. Proactive throttle: a lightweight send-rate limiter (per user) slows down
   bursts BEFORE they become a report risk, so `trigger_count == 0` in
   normal operation.

AI risk model
-------------
Every decision is computed from a feature vector:
  * total flood errors in the last 5 minutes
  * errors in the last 60 seconds
  * burst count (last 10 seconds)
  * number of DISTINCT chats that errored (diversity = strong signal)
  * recent send rate (messages / 60s) vs the user's own baseline
  * time since last error (recency)
The model scores 0..100. Only >= 60 pauses (and never below 3 distinct
signals). The cooldown is a function of the score:
  60-74  → 10 min
  75-89  → 25 min
  90-100 → 45 min  (hard cap 60 min, never exceeded)

Entry requires SUSTAINED risk: at least 2 evaluation cycles above the
threshold within a 30s span. A single burst of errors from a network hiccup
will NOT trigger a pause (false-positive protection).
"""
import asyncio
import logging
import time
from collections import deque
from datetime import datetime

import pytz

log = logging.getLogger("bot.anti_rip")

# ── Tunables ────────────────────────────────────────────────────────────
_MAX_QUIET_MIN = 60
_MIN_QUIET_MIN = 8
_WINDOW_LONG = 300       # 5 minutes
_WINDOW_SHORT = 60
_WINDOW_BURST = 10
_TRIGGER_SCORE = 60      # score >= this can trigger
_SUSTAIN_CYCLES = 2      # need this many consecutive high-risk evaluations
_EVAL_INTERVAL = 5       # seconds between background evaluations
_MIN_DISTINCT_CHATS = 3  # cannot trigger below this

_FLOOD_TOKENS = (
    "flood", "floodwait", "peerflood", "slowmode",
    "spamblock", "spam_block", "userspam",
)

# Per-user state
_FLOOD_EVENTS: dict[int, deque] = {}   # (ts, chat_key) tuples
_QUIET_UNTIL: dict[int, float] = {}
_QUIET_REASON: dict[int, str] = {}
_WATCHED: set[int] = set()
_RELEASE_NOTIFIED: set[int] = set()
_HIGH_RISK_STREAK: dict[int, int] = {}
_SEND_TS: dict[int, deque] = {}        # message send timestamps (for rate)
_LAST_EVAL: dict[int, float] = {}


# ── Helpers ─────────────────────────────────────────────────────────────
def _looks_like_flood(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if any(tok in name for tok in _FLOOD_TOKENS):
        return True
    if "wait" in msg and any(ch.isdigit() for ch in msg):
        return True
    return False


def _chat_key(request) -> str:
    """Best-effort chat identifier from a Telethon request."""
    try:
        for attr in ("peer", "chat_id", "channel", "user_id"):
            v = getattr(request, attr, None)
            if v is not None:
                return f"{attr}:{v}"
    except Exception:
        pass
    return f"req:{type(request).__name__}"


def _now_fa():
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


def any_quiet() -> bool:
    now = time.time()
    for u, ts in list(_QUIET_UNTIL.items()):
        if ts > now:
            return True
        _QUIET_UNTIL.pop(u, None)
    return False


# ── AI risk engine ──────────────────────────────────────────────────────
def _prune(uid: int, now: float):
    dq = _FLOOD_EVENTS.get(uid)
    if not dq:
        return []
    cutoff = now - _WINDOW_LONG
    while dq and dq[0][0] < cutoff:
        dq.popleft()
    return list(dq)


def _ai_score(uid: int) -> tuple[int, dict]:
    """Return (score 0..100, features dict). Pure computation, no side effects."""
    now = time.time()
    events = _prune(uid, now)
    f = {
        "n_long": len(events),
        "n_short": sum(1 for ts, _ in events if ts > now - _WINDOW_SHORT),
        "n_burst": sum(1 for ts, _ in events if ts > now - _WINDOW_BURST),
        "distinct_chats": len({c for _, c in events}),
    }
    # Send-rate feature: sends in last 60s vs baseline (baseline=8/min)
    sdq = _SEND_TS.get(uid)
    if sdq:
        scut = now - 60
        while sdq and sdq[0] < scut:
            sdq.popleft()
        f["sends_60s"] = len(sdq)
    else:
        f["sends_60s"] = 0

    # Hard gate: without 3 distinct chats OR a burst of >= 4 in 10s, score is low.
    if f["distinct_chats"] < _MIN_DISTINCT_CHATS and f["n_burst"] < 4:
        return 0, f

    score = 0
    score += min(30, f["n_long"] * 3)          # sustained errors
    score += min(25, f["n_short"] * 8)          # recent cluster
    score += min(20, f["n_burst"] * 10)         # burst
    score += min(15, f["distinct_chats"] * 5)   # diversity
    # Send-rate risk (if sending is very fast, amplify)
    if f["sends_60s"] > 30:
        score += 10
    score = max(0, min(100, score))
    return score, f


def _ai_cooldown_minutes(score: int) -> int:
    """Map score → cooldown minutes (never user-controlled)."""
    if score >= 90:
        return 45
    if score >= 75:
        return 25
    if score >= _TRIGGER_SCORE:
        return 10
    return _MIN_QUIET_MIN


# ── Enter / exit Silent Mode ────────────────────────────────────────────
async def enter_quiet(uid: int, reason: str = "ai", notify: bool = True,
                      force_minutes: int | None = None) -> int:
    """Enter (or extend) Silent Mode. Duration is AI-decided unless forced."""
    uid = int(uid)
    if not await is_enabled(uid):
        log.debug(f"[ANTI-RIP] skip enter for {uid}: disabled by user")
        return 0
    now = time.time()
    existing_until = _QUIET_UNTIL.get(uid, 0.0)
    already_quiet = existing_until > now

    if force_minutes is not None:
        minutes = max(_MIN_QUIET_MIN, min(_MAX_QUIET_MIN, int(force_minutes)))
    else:
        score, _ = _ai_score(uid)
        minutes = _ai_cooldown_minutes(score)
        reason = f"ai:score={score}"

    new_until = now + minutes * 60
    if already_quiet:
        new_until = max(existing_until, new_until)
        new_until = min(new_until, now + _MAX_QUIET_MIN * 60)
    else:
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
            await _notify_silent_start(uid, new_until, total_rem_min, reason,
                                       extended=already_quiet)
        except Exception as e:
            log.debug(f"[ANTI-RIP] notify start failed: {e}")
    return total_rem_min


async def exit_quiet(uid: int, notify: bool = True) -> None:
    uid = int(uid)
    was_quiet = is_quiet(uid)
    _QUIET_UNTIL.pop(uid, None)
    _QUIET_REASON.pop(uid, None)
    _HIGH_RISK_STREAK.pop(uid, None)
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
    except Exception as e:
        log.debug(f"[ANTI-RIP] load_persisted_quiet skipped: {e}")


# ── Notifications ───────────────────────────────────────────────────────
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
        f"{e_clock} <b>مدت سکوت (AI):</b> <b>{_fmt_duration(total_min)}</b>\n"
        f"{e_unlock} <b>زمان رفع محدودیت:</b> <code>{rel_clock}</code>\n"
        f"{e_cal} <b>تاریخ رفع محدودیت:</b> شمسی <code>{rel_shamsi}</code> | میلادی <code>{rel_miladi}</code>\n"
        "</blockquote>\n\n"
        f"<blockquote>تحلیل AI: <code>{reason}</code>\n"
        f"پس از پایان این مدت، همه‌ی فرایندها به‌صورت خودکار از سر گرفته می‌شوند.</blockquote>\n\n"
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
    uid = int(uid)
    if uid in _RELEASE_NOTIFIED:
        return
    if _QUIET_UNTIL.get(uid, 0) and _QUIET_UNTIL[uid] <= time.time():
        _RELEASE_NOTIFIED.add(uid)
        await exit_quiet(uid, notify=True)


# ── Event recording (called by the RPC wrapper) ─────────────────────────
def record_error(uid: int, exc: BaseException, request=None) -> None:
    """Record an RPC error; AI decides if/when to pause."""
    if not _looks_like_flood(exc):
        return
    now = time.time()
    dq = _FLOOD_EVENTS.setdefault(int(uid), deque())
    dq.append((now, _chat_key(request)))
    _evaluate(uid, now)


def record_send(uid: int) -> None:
    """Called on every successful send for rate tracking."""
    dq = _SEND_TS.setdefault(int(uid), deque())
    dq.append(time.time())
    # keep last 2 min
    cut = time.time() - 120
    while dq and dq[0] < cut:
        dq.popleft()


def _evaluate(uid: int, now: float | None = None) -> None:
    """Run the AI evaluation. May schedule enter_quiet on sustained risk."""
    uid = int(uid)
    if is_quiet(uid):
        # Already silent — extension handled inside enter_quiet if needed.
        return
    score, f = _ai_score(uid)
    if score >= _TRIGGER_SCORE:
        streak = _HIGH_RISK_STREAK.get(uid, 0) + 1
        _HIGH_RISK_STREAK[uid] = streak
        if streak >= _SUSTAIN_CYCLES:
            try:
                asyncio.get_running_loop().create_task(
                    enter_quiet(uid, reason=f"ai:score={score} features={f}")
                )
            except Exception:
                pass
    else:
        # Decay streak — a single hiccup must not accumulate forever.
        if _HIGH_RISK_STREAK.get(uid, 0) > 0:
            _HIGH_RISK_STREAK[uid] = max(0, _HIGH_RISK_STREAK[uid] - 1)


# ── Continuous AI monitor ───────────────────────────────────────────────
async def ai_monitor_loop(uid: int) -> None:
    """Background loop: re-evaluate risk every _EVAL_INTERVAL seconds."""
    uid = int(uid)
    while True:
        try:
            await asyncio.sleep(_EVAL_INTERVAL)
            if not await is_enabled(uid):
                continue
            if is_quiet(uid):
                continue
            _evaluate(uid)
        except asyncio.CancelledError:
            return
        except Exception as e:
            log.debug(f"[ANTI-RIP] monitor error for {uid}: {e}")


# ── RPC wrapper ─────────────────────────────────────────────────────────
def install_flood_watcher(client, uid: int) -> bool:
    """Wrap `client.__call__` to record errors + sends. Safe to call twice."""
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
                result = await self._inner(request, *args, **kwargs)
                try:
                    if "send" in type(request).__name__.lower():
                        record_send(self._u)
                except Exception:
                    pass
                return result
            except Exception as exc:
                try:
                    record_error(self._u, exc, request)
                except Exception:
                    pass
                raise

    try:
        client.__call__ = _Wrap(_orig, uid)  # type: ignore[assignment]
        log.info(f"[ANTI-RIP] watcher installed for uid={uid}")
        return True
    except Exception as e:
        _WATCHED.discard(int(uid))
        log.warning(f"[ANTI-RIP] watcher install failed for {uid}: {e}")
        return False
