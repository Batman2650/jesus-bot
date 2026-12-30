import asyncio
import logging
import os as _os
import time as _time
from telethon import events

# Global Queue for OSINT requests
OSINT_QUEUE = asyncio.Queue()
from selfbot.client import build_client
from selfbot.loader import load_plugins
from bot.database import get_all_active_users, get_decrypted_session, get_all_meow_active_users

log = logging.getLogger("selfbot.manager")

# Read ADMIN_ID from env directly so this module is usable on selfonly hosts
# where bot.main cannot import (BOT_TOKEN may not be set there).
_admin_id_raw = (_os.getenv("ADMIN_ID") or "").strip()
ADMIN_ID = int(_admin_id_raw) if _admin_id_raw.isdigit() else 0

# Unique id for THIS process/host. Two replicas must never run the same
# user's Telethon session simultaneously — Telegram revokes the auth key
# (AuthKeyDuplicatedError) which looks like 'session invalid' to the user.
HOST_ID = (_os.getenv("INSTANCE_ID") or _os.getenv("RENDER_INSTANCE_ID")
           or _os.getenv("HOSTNAME") or "host-unknown")[:64]

ACTIVE_CLIENTS = {}

# Diagnostics exposed in /health: is the manager loop actually cycling, and
# where did it last fail? (Empty ACTIVE_CLIENTS + empty LAST_START_ERRORS
# previously gave no hint whether the loop was dead or hung mid-connect.)
LOOP_STATS = {
    "cycles": 0,
    "last_cycle_at": None,
    "last_error": None,
    "last_error_at": None,
    "started_at": _time.time(),
}


async def _notify_session_revoked(user_id):
    """Tell the user (via the management bot) that their selfbot session died."""
    try:
        from bot.main import bot as _mgmt_bot
        await _mgmt_bot.send_message(
            int(user_id),
            "⚠️ <b>سشن سلف شما باطل شد</b>\n\n"
            "سلف‌بات شما از حساب خارج شده است. برای ادامه، از منوی «✨ ساخت سلف» "
            "دوباره وارد شوید.",
            parse_mode="HTML",
        )
    except Exception as _ne:
        log.debug(f"notify session revoked failed for {user_id}: {_ne}")
LAST_START_ERRORS = {}  # user_id -> human-readable reason of the last failed start

async def process_osint_request(req):
    from selfbot.config import config
    target = req['target']
    user_id = req['user_id']
    log.info(f"Starting OSINT for {target} (user {user_id})")
    
    # Strictly use the admin's client
    client = ACTIVE_CLIENTS.get(ADMIN_ID)
    if not client or not client.is_connected():
        if user_id in ACTIVE_CLIENTS:
            await ACTIVE_CLIENTS[user_id].send_message("me", "❌ خطا: اکانت ادمین برای استعلام در دسترس نیست. لطفاً بعداً تلاش کنید.")
        return

    success = False
    clean_text = ""
    try:
        TARGET_BOT = "@funstatloper_bot"
        async with client.conversation(TARGET_BOT, timeout=15) as conv:
            sent_msg = await conv.send_message(target)
            await sent_msg.delete()
            
            import re
            while True:
                response = await conv.get_response()
                txt = response.text
                clean_txt = re.sub(r'[^\x00-\x7F]+', '', txt).lower()
                if "⏳" in txt or "for da" in clean_txt or "looking" in clean_txt or "loading" in clean_txt or "searching" in clean_txt or len(txt) < 50:
                    await response.delete()
                    continue
                break
            await response.delete()
            clean_text = response.text.split("Sτiсқеrs℮tѕ:")[0].strip()
            success = True
    except Exception as e:
        log.error(f"OSINT failed for {target}: {type(e).__name__} - {e}")

    if user_id in ACTIVE_CLIENTS:
        if success and clean_text:
            await ACTIVE_CLIENTS[user_id].send_message("me", f"🔍 **نتیجه استعلام `{target}`:**\n\n{clean_text}\n\n✨ **Jesus Self** ✨")
        else:
            await ACTIVE_CLIENTS[user_id].send_message("me", f"❌ **متاسفانه موفق به دریافت اطلاعات برای `{target}` نشدیم.**\n\nلطفاً دوباره تلاش کنید.")
    else:
        log.error(f"User {user_id} has no active client to receive OSINT result.")

async def osint_processor():
    while True:
        req = await OSINT_QUEUE.get()
        log.info(f"Processing OSINT request for {req['target']} from user {req['user_id']}")
        asyncio.create_task(process_osint_request(req))

WATCHDOG_TASKS = {}

# ── Self-heal state ────────────────────────────────────────────────────
# Tracks consecutive failures so we can distinguish a transient hiccup from
# a genuinely dead client / ghost claim (panel shows ON but selfbot is silent).
_PROBE_FAILS = {}    # user_id -> consecutive liveness probe failures
_OWNED_BLOCKED = {}  # user_id -> consecutive "owned elsewhere" cycles
_START_LOCKS = {}    # user_id -> asyncio.Lock (prevents concurrent start)
_INVALID_RETRY_AT = {}   # user_id -> next epoch time to re-try a flagged session
_ADMIN_RETRY_AT = [0.0]  # admin start backoff after a failed attempt (mutable cell)
_LAST_ACTIVE_CACHE = {"list": [], "ts": 0.0}  # survives DB hiccups


def _start_lock(uid):
    lock = _START_LOCKS.get(uid)
    if lock is None:
        lock = asyncio.Lock()
        _START_LOCKS[uid] = lock
    return lock


async def _is_alive(client, timeout=15.0):
    """Real network roundtrip. get_me() caches, so we send a lightweight RPC
    (updates.GetStateRequest) that ALWAYS hits the server."""
    try:
        from telethon.tl import functions as _tlf
        await asyncio.wait_for(
            client(_tlf.updates.GetStateRequest()),
            timeout=timeout,
        )
        return True
    except Exception:
        return False


async def _watch_client(user_id, client):
    """STAY-CONNECTED supervisor.

    Unlike the old version (which dropped the client on any disconnect and
    relied on manager_loop to rebuild it — leaving a gap), this loop
    reconnects IN PLACE. The client stays in ACTIVE_CLIENTS the whole time,
    and the DB ownership claim is renewed continuously.

    Only exits when:
      - the user really turned the selfbot OFF in DB (is_active=0), or
      - Telegram revoked the session (AuthKeyDuplicated / AuthKeyUnregistered /
        SessionRevoked) — reconnecting forever would be pointless then.
    """
    async def _heartbeat():
        try:
            from bot.database import renew_selfbot as _renew
            while True:
                await asyncio.sleep(20)
                try:
                    await _renew(user_id, HOST_ID)
                except Exception:
                    pass
        except asyncio.CancelledError:
            return

    async def _liveness():
        """Detect half-dead sockets. ONLY calls disconnect() — the outer
        supervisor loop is responsible for reconnecting. Calling connect()
        here as well would race with the outer loop and cause AuthKeyDuplicated.
        """
        try:
            while True:
                await asyncio.sleep(90)
                try:
                    if not client.is_connected():
                        continue
                    if await _is_alive(client):
                        _PROBE_FAILS.pop(user_id, None)
                        continue
                    _PROBE_FAILS[user_id] = _PROBE_FAILS.get(user_id, 0) + 1
                    fails = _PROBE_FAILS[user_id]
                    log.warning(f"[KEEP-ALIVE] liveness fail #{fails}/3 for user {user_id}")
                    if fails >= 3:
                        _PROBE_FAILS.pop(user_id, None)
                        log.warning(f"[KEEP-ALIVE] half-dead socket for {user_id}; forcing disconnect (supervisor will reconnect)")
                        try:
                            await client.disconnect()
                        except Exception:
                            pass
                except asyncio.CancelledError:
                    raise
                except Exception as le:
                    log.warning(f"[KEEP-ALIVE] liveness loop error: {le}")
        except asyncio.CancelledError:
            return

    async def _user_off():
        try:
            from bot.database import get_user as _gu
            row = await _gu(user_id)
            return (row is not None and not bool(row.get('is_active')))
        except Exception:
            return False

    async def _session_revoked(exc):
        name = type(exc).__name__.lower()
        msg = str(exc).lower()
        return any(k in name for k in ("authkeyduplicated", "authkeyunregistered", "sessionrevoked")) or \
               any(k in msg for k in ("auth key duplicated", "authkeyduplicated", "auth_key_duplicated",
                                      "authkeyunregistered", "session revoked", "authorization revoked"))

    hb_task = asyncio.create_task(_heartbeat())
    live_task = asyncio.create_task(_liveness())
    backoff = 2
    try:
        while True:
            try:
                if not client.is_connected():
                    await client.connect()
                await client.run_until_disconnected()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning(f"[KEEP-ALIVE] client {user_id} run error: {type(e).__name__}: {e}")
                if await _session_revoked(e):
                    log.error(f"[KEEP-ALIVE] session revoked for {user_id}; stopping (user must re-login)")
                    break
            # We reach here if run_until_disconnected() returned (=disconnected)
            if await _user_off():
                log.info(f"[KEEP-ALIVE] user {user_id} OFF in DB; stopping supervisor")
                break
            try:
                from bot.anti_rip import is_quiet as _is_q2, quiet_remaining as _qr2
                if _is_q2(user_id):
                    # Anti-Rip: keep the socket down while silent, then
                    # reconnect once the deadline passes. Do NOT exit the
                    # supervisor so the account stays alive and resumes
                    # seamlessly.
                    _rem = _qr2(user_id) or 30
                    log.warning(f"[ANTI-RIP] {user_id} silent; pausing reconnect for {_rem}s")
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
                    await asyncio.sleep(min(_rem, 600))
                    continue
            except Exception:
                pass
            log.warning(f"[KEEP-ALIVE] {user_id} disconnected; reconnecting in {backoff}s")
            await asyncio.sleep(backoff)
            # Exponential backoff, capped at 30s. Reset once reconnected for a while.
            backoff = min(30, backoff * 2)
            try:
                await client.connect()
                # Successfully reconnected — reset backoff AND clear stale errors
                backoff = 2
                LAST_START_ERRORS.pop(user_id, None)
                log.info(f"[KEEP-ALIVE] {user_id} reconnected successfully")
            except asyncio.CancelledError:
                raise
            except Exception as ce:
                log.warning(f"[KEEP-ALIVE] reconnect failed for {user_id}: {type(ce).__name__}: {ce}")
                if await _session_revoked(ce):
                    log.error(f"[KEEP-ALIVE] session revoked on reconnect for {user_id}; stopping")
                    break
                continue
    finally:
        if not hb_task.done():
            hb_task.cancel()
        if not live_task.done():
            live_task.cancel()
        try:
            await client.disconnect()
        except Exception:
            pass
        ACTIVE_CLIENTS.pop(user_id, None)
        WATCHDOG_TASKS.pop(user_id, None)
        try:
            from bot.database import release_selfbot as _rel
            await _rel(user_id, HOST_ID)
        except Exception:
            pass
        log.warning(f"[KEEP-ALIVE] supervisor for {user_id} exited")

async def start_user_client(user_id, session_string, force_claim=False):
    async with _start_lock(user_id):
        await _start_user_client_impl(user_id, session_string, force_claim)


async def _start_user_client_impl(user_id, session_string, force_claim=False):
    LAST_START_ERRORS.pop(user_id, None)
    if user_id in ACTIVE_CLIENTS:
        # A supervisor owns this client. Do NOT kill it based on a single probe
        # failure — the supervisor handles reconnection in place. Only take over
        # if the supervisor task is dead (crashed).
        wd = WATCHDOG_TASKS.get(user_id)
        if wd is not None and not wd.done():
            return
        log.warning(f"[SELF-HEAL] user {user_id} has client but dead supervisor; restarting")
        await stop_user_client(user_id)
    if not session_string:
        LAST_START_ERRORS[user_id] = "سشن خالی است (دوباره «✨ ساخت سلف» را انجام دهید)"
        log.warning(f"Skip starting selfbot for user {user_id}: empty session (will retry next cycle)")
        # Do NOT flag the session as permanently invalid: an empty value here can
        # also mean a transient DB read / decrypt hiccup, and a permanent flag
        # forced users to re-login for no reason.
        return
    # Banned users never get a client — enforced here so a stale DB row / panel
    # toggle can't resurrect a banned selfbot.
    try:
        from bot.database import is_user_banned as _isb
        if await _isb(user_id):
            LAST_START_ERRORS[user_id] = "این حساب توسط مدیر مسدود شده است."
            log.info(f"Skip starting selfbot for user {user_id}: banned")
            return
    except Exception:
        pass
    # Users flagged invalid are retried every 15 min (gentle, no Telegram spam)
    # so a session that was only falsely flagged after a network outage heals
    # itself and the user never needs to re-login.
    try:
        from bot.database import is_session_invalid as _isi
        # The admin selfbot uses SESSION_STRING from env, not the DB row, so a
        # stale 'invalid' flag on the admin row must never block it.
        if user_id != ADMIN_ID and await _isi(user_id):
            _now = _time.time()
            _due = _INVALID_RETRY_AT.get(user_id, 0)
            if _now < _due:
                LAST_START_ERRORS[user_id] = "سشن باطل — از منوی «✨ ساخت سلف» دوباره لاگین کن"
                log.info(f"Skip starting selfbot for user {user_id}: session flagged invalid (retry in {int(_due-_now)}s)")
                return
            _INVALID_RETRY_AT[user_id] = _now + 900
            log.warning(f"[SELF-HEAL] retrying flagged-invalid session for {user_id} to auto-clear a false flag")
    except Exception:
        pass
    # Mandatory join gate (DISABLED for now — buggy).
    try:
        import bot.main as _bmj
        if getattr(_bmj, "MANDATORY_JOIN_ENABLED", False):
            _mnj = _bmj._mandatory_not_joined
            _nj = await _mnj(int(user_id))
            if _nj:
                _names = "، ".join([c.get("title") or str(c.get("chat_id")) for c in _nj])
                LAST_START_ERRORS[user_id] = (
                    f"برای استفاده از سلف‌بات اول باید عضو کانال(های) زیر بشی: {_names}"
                )
                log.info(f"Skip starting selfbot for {user_id}: not joined mandatory channels: {_names}")
                return
    except Exception as _jge:
        log.debug(f"[mandatory] check failed for {user_id}: {_jge}")
    try:
        client = build_client(session_string)
    except Exception as build_err:
        LAST_START_ERRORS[user_id] = f"ساخت کلاینت ناموفق: {type(build_err).__name__}: {str(build_err)[:120]}"
        log.error(f"build_client failed for {user_id}: {build_err}")
        return
    # Claim ownership in DB before connecting — refuse if another live host owns it.
    # Exception: the admin selfbot is force-claimed by the process that holds the
    # polling lock (by design only one such process exists), so a ghost claim left
    # by a dead replica can never block the admin forever.
    try:
        from bot.database import claim_selfbot as _claim, has_poll_lock as _has_lock
        _force = force_claim or (user_id == ADMIN_ID and _has_lock())
        if not await _claim(user_id, HOST_ID, force=_force):
            LAST_START_ERRORS[user_id] = (
                "این سلف همین حالا روی نمونهٔ دیگری از سرور در حال اجراست. "
                "چند لحظه صبر کن و دوباره تلاش کن."
            )
            log.warning(f"Skip starting selfbot for {user_id}: owned by another host")
            try:
                await client.disconnect()
            except Exception:
                pass
            return
    except Exception as _ce:
        log.warning(f"claim_selfbot failed for {user_id}: {_ce}")
    from selfbot.client import authorize_client as _authorize
    me = None
    start_exc = None
    try:
        me = await _authorize(client)
    except EOFError as _eof:
        # Retry 3x with a FRESH session fetch from DB. This handles three cases:
        #   1) transient decrypt hiccup that returned a slightly stale string
        #   2) a duplicate replica that just got killed — its session may have
        #      been briefly invalidated; a retry after a short delay often works
        #   3) genuine revoked session — we only give up after 3 retries
        log.warning(f"[START] EOFError for {user_id}; will retry with fresh session")
        for _try in range(3):
            await asyncio.sleep(3)
            try:
                from bot.database import get_decrypted_session as _gds2, release_selfbot as _rel2
                await _rel2(user_id, HOST_ID)
                _fresh = await _gds2(user_id)
                if not _fresh:
                    log.warning(f"[START] retry {_try+1}/3: fresh session empty")
                    continue
                try:
                    await client.disconnect()
                except Exception:
                    pass
                _new_client = build_client(_fresh)
                me = await _authorize(_new_client)
                if me is not None:
                    client = _new_client
                    log.info(f"[START] retry {_try+1}/3 succeeded for {user_id}")
                    start_exc = None
                    break
            except EOFError:
                log.warning(f"[START] retry {_try+1}/3 EOFError persists")
                continue
            except Exception as _re:
                log.warning(f"[START] retry {_try+1}/3 error: {type(_re).__name__}: {_re}")
                continue
        if me is None:
            LAST_START_ERRORS[user_id] = (
                "سشن باطل شده. دلایل احتمالی:\n"
                "• تلگرام سشن را باطل کرده (لاگین هم‌زمان از دستگاه دیگر یا دو نسخهٔ Render)\n"
                "• روی Render بیش از یک Web Service از این repo فعال است — یکی را Suspend کن\n"
                "• کلید ENCRYPTION_KEY عوض شده و سشن قابل رمزگشایی نیست\n\n"
                "راه‌حل: از منوی «✨ ساخت سلف» دوباره لاگین کن."
            )
            log.error(f"[START] all 3 EOFError retries failed for {user_id} — transient, will retry later")
            # EOFError is a transport/network failure, NOT proof that Telegram
            # revoked the key. Marking the session invalid here is what caused
            # valid sessions to be flagged as dead after network hiccups.
            _INVALID_RETRY_AT[user_id] = _time.time() + 300
            try:
                from bot.database import release_selfbot as _rel
                await _rel(user_id, HOST_ID)
            except Exception:
                pass
            try:
                await client.disconnect()
            except Exception:
                pass
            return
    except Exception as start_err:
        LAST_START_ERRORS[user_id] = f"اتصال/ورود ناموفق: {type(start_err).__name__}: {str(start_err)[:140]}"
        log.error(f"Failed to start selfbot for user {user_id}: {type(start_err).__name__}: {start_err}")
        # Rotate to the next MTProxy if the current one failed (DPI reset etc.)
        try:
            from selfbot.proxy_pool import mark_bad as _mb, get_next_proxy as _gn
            _cur = (_os.getenv("TG_PROXY") or "").strip()
            if _cur:
                _mb(_cur)
            _nxt = _gn()
            if _nxt:
                _os.environ["TG_PROXY"] = _nxt
                log.info(f"[proxy_pool] rotated to next MTProxy after failure: {_nxt[:60]}...")
        except Exception as _re:
            log.debug(f"[proxy_pool] rotation failed: {_re}")
        try:
            from bot.database import release_selfbot as _rel
            await _rel(user_id, HOST_ID)
        except Exception:
            pass
        try:
            await client.disconnect()
        except Exception:
            pass
        return
    if me is None:
        LAST_START_ERRORS[user_id] = "سشن معتبر نیست (get_me خالی برگشت)"
        log.error(f"Client started for {user_id} but get_me() returned None (will retry, not deactivating)")
        try:
            from bot.database import release_selfbot as _rel
            await _rel(user_id, HOST_ID)
        except Exception:
            pass
        try:
            await client.disconnect()
        except Exception:
            pass
        return
    try:
        # Anti-Rip: install flood watcher so high FloodWait volume auto-triggers
        # Silent Mode without any per-plugin bookkeeping.
        try:
            from bot.anti_rip import install_flood_watcher as _ifw
            _ifw(client, user_id)
        except Exception as _arw:
            log.debug(f"[ANTI-RIP] watcher install skipped for {user_id}: {_arw}")
        load_plugins(client, owner_id=user_id)
        ACTIVE_CLIENTS[user_id] = client
        # Clear stale error so the panel shows 🟢 (this was the cause of persistent
        # yellow: LAST_START_ERRORS from an old failed attempt stayed forever).
        LAST_START_ERRORS.pop(user_id, None)
        # Clear invalid flag — successful start means session is healthy.
        try:
            from bot.database import clear_session_invalid as _csi
            await _csi(user_id)
        except Exception:
            pass
        log.info(f"Started selfbot for user {user_id}")
        WATCHDOG_TASKS[user_id] = asyncio.create_task(_watch_client(user_id, client))
    except Exception as e:
        LAST_START_ERRORS[user_id] = f"بارگذاری افزونه‌ها ناموفق: {type(e).__name__}: {str(e)[:140]}"
        log.error(f"Failed to start selfbot for user {user_id}: {type(e).__name__}: {e}")
        ACTIVE_CLIENTS.pop(user_id, None)
        try:
            from bot.database import release_selfbot as _rel
            await _rel(user_id, HOST_ID)
        except Exception:
            pass
        try:
            await client.disconnect()
        except Exception:
            pass

async def stop_user_client(user_id):
    if user_id in ACTIVE_CLIENTS:
        client = ACTIVE_CLIENTS.pop(user_id, None)
        task = WATCHDOG_TASKS.pop(user_id, None)
        if task and not task.done():
            task.cancel()
        try:
            if client:
                await client.disconnect()
        except Exception:
            pass
        # Cancel plugin background loops so the account truly goes idle
        # (personalization loops, tabchi, save_cat scanner, fishing/meow tasks).
        try:
            from selfbot.plugins.personalization import _RUNNING_TASKS as _PERSON_TASKS
            for t in _PERSON_TASKS.pop(user_id, []) or []:
                if t and not t.done():
                    t.cancel()
        except Exception:
            pass
        try:
            from selfbot.plugins.tabchi import _RUNNING as _TABCHI
            # tabchi keys are now uid (user_id), not id(client)
            t = _TABCHI.pop(int(user_id), None)
            if t and not t.done():
                try:
                    t.cancel()
                except Exception:
                    pass
            # Belt + suspenders: also cancel any stale tasks keyed by id(client)
            if client is not None:
                stale = _TABCHI.pop(id(client), None)
                if stale and not stale.done():
                    try:
                        stale.cancel()
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            from selfbot.plugins.fishing import FISHING_TASKS as _FISH
            # New keys are (uid, chat_id) tuples. Cancel all belonging to this user.
            for _k in list(_FISH.keys()):
                if isinstance(_k, tuple) and len(_k) == 2 and int(_k[0]) == int(user_id):
                    ft = _FISH.pop(_k, None)
                    if ft and not ft.done():
                        try:
                            ft.cancel()
                        except Exception:
                            pass
                elif not isinstance(_k, tuple):
                    # legacy int key — cannot attribute, skip
                    pass
        except Exception:
            pass
        try:
            from selfbot.plugins.meow import MEOW_TASKS as _MEOW
            from bot.database import get_all_meow_active_users as _gm
            for mu in await _gm():
                if mu['user_id'] == user_id:
                    try:
                        cid = int(mu['meow_chat_id'])
                    except (TypeError, ValueError):
                        continue
                    mt = _MEOW.pop(cid, None)
                    if mt and not mt.done():
                        mt.cancel()
        except Exception:
            pass
        try:
            from selfbot.plugins.fridge import FRIDGE_TASKS as _FR
            # New keys are (uid, chat_id) tuples. Cancel all for this user.
            for _k in list(_FR.keys()):
                if isinstance(_k, tuple) and len(_k) == 2 and int(_k[0]) == int(user_id):
                    ft = _FR.pop(_k, None)
                    if ft and not ft.done():
                        try:
                            ft.cancel()
                        except Exception:
                            pass
        except Exception:
            pass
        try:
            from bot.database import release_selfbot as _rel
            await _rel(user_id, HOST_ID)
        except Exception:
            pass
        log.info(f"Stopped selfbot for user {user_id}")

async def _manager_loop_body():
    from selfbot.config import config
    import os as _os
    # Sharding: split user selfbots across hosts to avoid double-login and share load.
    #   SHARD=0, SHARD_TOTAL=2 → this host handles users with (user_id % 2 == 0)
    #   SHARD=1, SHARD_TOTAL=2 → odd user ids
    try:
        SHARD = int(_os.getenv("SHARD", "0"))
        SHARD_TOTAL = max(1, int(_os.getenv("SHARD_TOTAL", "1")))
    except Exception:
        SHARD, SHARD_TOTAL = 0, 1
    if SHARD < 0 or SHARD >= SHARD_TOTAL:
        SHARD = 0
    log.info(f"manager_loop shard={SHARD}/{SHARD_TOTAL}")

    def _owns(uid: int) -> bool:
        if SHARD_TOTAL <= 1:
            return True
        return (abs(int(uid)) % SHARD_TOTAL) == SHARD

    # Anti-Rip: hydrate persisted Silent Mode deadlines once at loop start.
    try:
        from bot.anti_rip import load_persisted_quiet as _lpq
        await _lpq()
    except Exception:
        pass
    while True:
        LOOP_STATS["cycles"] = int(LOOP_STATS.get("cycles") or 0) + 1
        LOOP_STATS["last_cycle_at"] = _time.time()
        try:
            # 1. Always ensure admin client is connected (only on the management host)
            role = (_os.getenv("ROLE", "all") or "all").strip().lower()
            if role == "selfonly":
                pass  # self-only host: skip admin client
            elif not config.SESSION_STRING:
                # Prevent infinite 'Please enter your phone' loop when env missing
                if not getattr(manager_loop, "_admin_warned", False):
                    log.error("SESSION_STRING is missing → admin selfbot cannot start (will retry silently)")
                    manager_loop._admin_warned = True  # type: ignore[attr-defined]
            else:
                # CRITICAL: only run the admin client if the DB row says is_active=1,
                # otherwise turning the admin self OFF in the panel would never stop it.
                # ADMIN_ALWAYS_ON=1 overrides (for setups that need the admin self always up).
                _admin_force = (_os.getenv("ADMIN_ALWAYS_ON", "0") or "0").strip().lower() in ("1", "true", "yes", "on")
                _admin_active = True
                if not _admin_force:
                    try:
                        from bot.database import get_user as _get_user
                        _arow = await _get_user(ADMIN_ID)
                        # Fail-open if the row is missing (first boot before login).
                        _admin_active = True if _arow is None else bool(_arow['is_active'])
                    except Exception as _e:
                        log.warning(f"Could not read admin is_active: {_e}; assuming active")
                        _admin_active = True
                admin_client = ACTIVE_CLIENTS.get(ADMIN_ID)
                if not _admin_active:
                    if admin_client:
                        log.info("Admin self is OFF in DB → stopping admin client")
                        await stop_user_client(ADMIN_ID)
                else:
                    # If a supervisor owns the admin client, let it reconnect
                    # in place — do NOT spawn a second connection.
                    if admin_client is None and _time.time() >= _ADMIN_RETRY_AT[0]:
                        log.info("Starting admin client...")
                        # Bound the connect attempt: a blocked Telegram network
                        # (Iran without TG_PROXY) used to hang this loop forever,
                        # leaving ACTIVE_CLIENTS and LAST_START_ERRORS empty.
                        try:
                            await asyncio.wait_for(
                                start_user_client(ADMIN_ID, config.SESSION_STRING),
                                timeout=90,
                            )
                        except asyncio.TimeoutError:
                            LAST_START_ERRORS[ADMIN_ID] = (
                                "اتصال به تلگرام بیش از ۹۰ ثانیه طول کشید — احتمالاً "
                                "TG_PROXY تنظیم نشده یا شبکه هاست به تلگرام دسترسی ندارد."
                            )
                            log.error("[ADMIN] start_user_client timed out after 90s")
                        except asyncio.CancelledError:
                            raise
                        except Exception as _adm_e:
                            LAST_START_ERRORS[ADMIN_ID] = f"{type(_adm_e).__name__}: {str(_adm_e)[:140]}"
                            log.error(f"[ADMIN] start failed: {type(_adm_e).__name__}: {_adm_e}")
                        # If the env SESSION_STRING was rejected, a fresher session may
                        # exist in the DB (saved from the last panel login). Trying it
                        # recovers the admin selfbot without a manual re-login.
                        if ADMIN_ID not in ACTIVE_CLIENTS:
                            _admin_err = str(LAST_START_ERRORS.get(ADMIN_ID) or "")
                            if any(k in _admin_err for k in ("SessionNotAuthorized", "not authorized", "returned no user", "revoked")):
                                try:
                                    from bot.database import get_decrypted_session as _gds_admin
                                    _db_admin_session = await _gds_admin(ADMIN_ID)
                                except Exception:
                                    _db_admin_session = None
                                if _db_admin_session and _db_admin_session != config.SESSION_STRING:
                                    log.warning("[ADMIN] env SESSION_STRING rejected; trying DB-stored session")
                                    try:
                                        await asyncio.wait_for(
                                            start_user_client(ADMIN_ID, _db_admin_session),
                                            timeout=90,
                                        )
                                    except Exception as _adm_e2:
                                        log.error(f"[ADMIN] DB session start failed: {type(_adm_e2).__name__}: {_adm_e2}")
                        if ADMIN_ID not in ACTIVE_CLIENTS:
                            # Don't hammer Telegram every 15s with a dead session.
                            _ADMIN_RETRY_AT[0] = _time.time() + 300
                    
            # 2. Only selfonly/all hosts may launch customer selfbots.
            # The manage host keeps the admin client but never starts user sessions.
            if role == "manage":
                users = []
                active_ids = {ADMIN_ID} if ADMIN_ID else set()
            else:
                # Cache active users so a transient Neon hiccup does not
                # silently stop every client ("panel says ON but it's dead").
                try:
                    _fresh = await get_all_active_users()
                    _LAST_ACTIVE_CACHE["list"] = list(_fresh or [])
                    import time as _tt
                    _LAST_ACTIVE_CACHE["ts"] = _tt.time()
                    users = list(_fresh or [])
                except Exception as _e:
                    log.warning(f"[SELF-HEAL] get_all_active_users failed ({_e}); using cache")
                    users = list(_LAST_ACTIVE_CACHE["list"])
                active_ids = {u['user_id'] for u in users}
                active_ids.add(ADMIN_ID)
            
            # 3. Start missing OR disconnected user clients (only users owned by this shard)
            for u in users:
                uid = u['user_id']
                if uid == ADMIN_ID:
                    continue
                if not _owns(uid):
                    continue
                existing = ACTIVE_CLIENTS.get(uid)
                if existing is not None:
                    # The keep-alive supervisor owns this client and will
                    # reconnect in place. Starting a second connection here
                    # would cause AuthKeyDuplicatedError → session revoked.
                    continue
                # Do not fight another live host for the same session — BUT if
                # we've been blocked for several cycles while DB says is_active=1,
                # assume the other host is dead (crashed Render replica leaves a
                # ghost claim) and force-claim to recover. This is the exact
                # "panel says ON but selfbot is silent, toggle fixes it" bug.
                force_claim = False
                try:
                    from bot.database import selfbot_is_owned_elsewhere as _owned
                    if await _owned(uid, HOST_ID):
                        blocked = _OWNED_BLOCKED.get(uid, 0) + 1
                        _OWNED_BLOCKED[uid] = blocked
                        # Do NOT force-claim quickly — a live host that's merely slow
                        # would be kicked out and cause selfbot ping-pong. Require
                        # 10 consecutive blocked cycles (≈150s, matching STALE).
                        if blocked >= 10:
                            force_claim = True
                            _OWNED_BLOCKED.pop(uid, None)
                            log.warning(f"[SELF-HEAL] forcing claim for {uid} after {blocked} blocked cycles (~{blocked*15}s) — assuming ghost owner")
                        else:
                            log.info(f"[SELF-HEAL] {uid} owned elsewhere (attempt {blocked}/10)")
                            continue
                    else:
                        _OWNED_BLOCKED.pop(uid, None)
                except Exception:
                    pass
                # Retry session fetch a few times on DB hiccups.
                decrypted_session = None
                for _try in range(3):
                    try:
                        decrypted_session = await get_decrypted_session(uid)
                    except Exception as _de:
                        log.warning(f"[SELF-HEAL] get_decrypted_session({uid}) failed (try {_try+1}): {_de}")
                        decrypted_session = None
                    if decrypted_session:
                        break
                    await asyncio.sleep(0.5)
                if decrypted_session:
                    await start_user_client(uid, decrypted_session, force_claim=force_claim)
                else:
                    log.warning(f"[SELF-HEAL] no session for {uid} after retries; will retry next cycle (NOT deactivating)")
                        
            # 4. Stop inactive clients.
            # Guard: only stop a client if the DB row REALLY says is_active=0.
            # A transient empty/failed get_all_active_users() must never turn
            # every running selfbot off (that looked like "random auto-off").
            for user_id in list(ACTIVE_CLIENTS.keys()):
                if user_id in active_ids:
                    continue
                try:
                    from bot.database import get_user as _gu
                    _row = await _gu(user_id)
                except Exception as _ge:
                    log.warning(f"Skip stopping {user_id}: DB read failed ({_ge})")
                    continue
                if _row is None:
                    # Row vanished? keep client, safer than a random shutdown.
                    log.warning(f"Skip stopping {user_id}: user row missing")
                    continue
                if bool(_row.get('is_active')):
                    # Still active in DB — do not stop.
                    continue
                await stop_user_client(user_id)
                    
            # 4.5 Restore active fishing tasks
            from selfbot.plugins.fishing import FISHING_TASKS, fishing_loop_wrapper
            from bot.database import get_all_fishing_active_users, get_fishing_interval
            try:
                from bot.anti_rip import is_quiet as _is_q
            except Exception:
                _is_q = lambda _u: False  # type: ignore
            fishing_users = [] if role == "manage" else await get_all_fishing_active_users()
            # Anti-Rip: while a user is in Silent Mode, do not restore ANY of
            # their background tasks (fishing/meow/fridge/tabchi). The tasks
            # self-exit when the quiet deadline expires and manager_loop
            # restores them on the next cycle.
            fishing_users = [fu for fu in fishing_users if not _is_q(fu['user_id'])]
            active_fishing_ids = set()
            for fu in fishing_users:
                try:
                    fcid = int(fu['meow_chat_id'])
                except (TypeError, ValueError):
                    log.warning(f"Skipping fishing restore for user {fu['user_id']}: invalid meow_chat_id={fu['meow_chat_id']!r}")
                    continue
                fuid = fu['user_id']
                active_fishing_ids.add(fcid)
                _fkey = (int(fuid), int(fcid))
                if _fkey not in FISHING_TASKS:
                    fclient = ACTIVE_CLIENTS.get(fuid)
                    if fclient and fclient.is_connected():
                        finterval = await get_fishing_interval(fuid)
                        if finterval:
                            FISHING_TASKS[_fkey] = asyncio.create_task(
                                fishing_loop_wrapper(fclient, fcid, finterval, fuid, immediate=False)
                            )
            for _fk in list(FISHING_TASKS.keys()):
                # Keys must be (uid, chat_id) tuples; drop legacy int keys safely.
                try:
                    _ok_key = isinstance(_fk, tuple) and len(_fk) == 2
                    _chat = int(_fk[1]) if _ok_key else int(_fk)
                except Exception:
                    _chat = None
                if _chat not in active_fishing_ids:
                    try:
                        FISHING_TASKS[_fk].cancel()
                    except Exception:
                        pass
                    FISHING_TASKS.pop(_fk, None)

            # 5. Forcefully restore active meow tasks
            from selfbot.plugins.meow import MEOW_TASKS, meow_loop_wrapper
            meow_users = [] if role == "manage" else await get_all_meow_active_users()
            try:
                meow_users = [mu for mu in meow_users if not _is_q(mu['user_id'])]
            except Exception:
                pass
            active_meow_ids = set()
            for mu in meow_users:
                try:
                    cid = int(mu['meow_chat_id'])
                except (TypeError, ValueError):
                    log.warning(f"Skipping meow restore for user {mu['user_id']}: invalid meow_chat_id={mu['meow_chat_id']!r}")
                    continue
                uid = mu['user_id']
                active_meow_ids.add(cid)
                
                if cid not in MEOW_TASKS:
                    client = ACTIVE_CLIENTS.get(uid)
                    if client and client.is_connected():
                        from bot.database import get_meow_interval
                        interval = await get_meow_interval(uid)
                        if interval:
                            log.info(f"Starting meow task for user {uid} in chat {cid} with interval {interval}")
                            MEOW_TASKS[cid] = asyncio.create_task(meow_loop_wrapper(client, cid, interval, immediate=False))
                        else:
                            log.info(f"Skipping meow task for user {uid} in chat {cid}: no interval set")
                        
            # Clean up tasks that are no longer active in DB
            for cid in list(MEOW_TASKS.keys()):
                if cid not in active_meow_ids:
                    MEOW_TASKS[cid].cancel()
                    del MEOW_TASKS[cid]
                        
            # 6. Clean up dead meow tasks
            for cid in list(MEOW_TASKS.keys()):
                try:
                    if MEOW_TASKS[cid].done():
                        del MEOW_TASKS[cid]
                except Exception:
                    pass

            # 5.5 Restore active fridge tasks
            try:
                from selfbot.plugins.fridge import FRIDGE_TASKS as _FRIDGE, fridge_loop_wrapper as _frlw
                from bot.database import get_all_fridge_active_users as _gfr, get_fridge_interval as _gfri
                _fridge_users = [] if role == "manage" else await _gfr()
                try:
                    _fridge_users = [fu for fu in _fridge_users if not _is_q(fu['user_id'])]
                except Exception:
                    pass
                _active_fridge_ids = set()
                for _fu in _fridge_users:
                    try:
                        _fcid = int(_fu['meow_chat_id'])
                    except (TypeError, ValueError):
                        continue
                    _fuid = _fu['user_id']
                    _active_fridge_ids.add(_fcid)
                    _frkey = (int(_fuid), int(_fcid))
                    if _frkey not in _FRIDGE:
                        _fclient = ACTIVE_CLIENTS.get(_fuid)
                        if _fclient and _fclient.is_connected():
                            _finterval = await _gfri(_fuid)
                            if _finterval:
                                _FRIDGE[_frkey] = asyncio.create_task(
                                    _frlw(_fclient, _fcid, _finterval, _fuid, immediate=False)
                                )
                for _frk in list(_FRIDGE.keys()):
                    try:
                        _ok_key = isinstance(_frk, tuple) and len(_frk) == 2
                        _fchat = int(_frk[1]) if _ok_key else int(_frk)
                    except Exception:
                        _fchat = None
                    if _fchat not in _active_fridge_ids:
                        try:
                            _FRIDGE[_frk].cancel()
                        except Exception:
                            pass
                        _FRIDGE.pop(_frk, None)
            except Exception as _fre:
                log.warning(f"Fridge restore failed: {_fre}")

            # 7. Mandatory-join enforcement — DISABLED for now (buggy).
            try:
                import bot.main as _bmj2
                if getattr(_bmj2, "MANDATORY_JOIN_ENABLED", False):
                    from bot.main import _mandatory_not_joined as _mnj, _mandatory_gate_markup as _mgm, _mandatory_gate_text as _mgt
                    for _uid in list(ACTIVE_CLIENTS.keys()):
                        if _uid == ADMIN_ID:
                            continue
                        try:
                            _nj = await _mnj(int(_uid))
                        except Exception:
                            _nj = []
                        if not _nj:
                            continue
                        log.warning(f"[MANDATORY] user {_uid} left mandatory channel(s) — stopping selfbot")
                        try:
                            await stop_user_client(int(_uid))
                        except Exception:
                            pass
                        try:
                            from bot.main import bot as _mgmt_bot
                            _kb = _mgm(_nj)
                            _txt = _mgt(_nj)
                            await _mgmt_bot.send_message(int(_uid), _txt, parse_mode="HTML", reply_markup=_kb)
                        except Exception as _ne:
                            log.debug(f"[MANDATORY] notify failed for {_uid}: {_ne}")
            except Exception as _mje:
                log.debug(f"[MANDATORY] loop check failed: {_mje}")

        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error(f"Manager loop error: {type(e).__name__} - {e}", exc_info=True)
            LOOP_STATS["last_error"] = f"{type(e).__name__}: {e}"
            LOOP_STATS["last_error_at"] = _time.time()

        await asyncio.sleep(15) # Optimized: check every 15 seconds to reduce DB load


async def manager_loop():
    """Run the manager loop under a watchdog.

    The loop touches the shared DB pool every cycle. If a DB call ever hangs,
    the loop silently stops cycling and every selfbot goes dark while the
    process still looks alive. This wrapper restarts the loop after 90s
    without a completed cycle.
    """
    while True:
        _task = asyncio.create_task(_manager_loop_body())
        try:
            while True:
                await asyncio.wait({_task}, timeout=30)
                if _task.done():
                    _task.result()
                    return
                _last = float(LOOP_STATS.get("last_cycle_at") or 0)
                if _last and (_time.time() - _last) > 90:
                    log.error("[WATCHDOG] manager loop stalled for >90s — restarting it")
                    _task.cancel()
                    try:
                        await asyncio.wait_for(_task, 10)
                    except Exception:
                        pass
                    break
        except asyncio.CancelledError:
            _task.cancel()
            raise
        except Exception as _me:
            log.error(f"[WATCHDOG] manager loop crashed: {type(_me).__name__}: {_me}", exc_info=True)
        await asyncio.sleep(2)
