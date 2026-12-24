"""Database pool guard.

Why this exists
---------------
The whole process (management bot, selfbot manager loop, heartbeats, /health)
shares ONE asyncpg pool. With the old settings (`max_size=2`) and no timeout on
`pool.acquire()`, a burst of queries (one per incoming message, see the enemies
plugin) queued every caller on the pool. asyncpg <0.32 can leave a connection
stuck after a cancelled query, which wedges the pool permanently: every DB call
waits forever, the manager loop stops cycling and the selfbot dies silently
while the process is still alive.

This module makes that impossible:
  * every `pool.acquire()` is wrapped with a hard timeout
  * a watchdog pings the pool every 25s and, after two consecutive failures,
    drops the pool so `init_db()` rebuilds it from scratch
"""
import asyncio
import logging
import time

log = logging.getLogger("bot.db_guard")

ACQUIRE_TIMEOUT = 12.0
PING_TIMEOUT = 8.0
WATCHDOG_INTERVAL = 25.0
FAILS_BEFORE_RESET = 2

_watchdog_task = None
_consecutive_fails = 0
_install_lock = None


class _TimeoutAcquireCtx:
    """Async context manager returned by the patched `pool.acquire()`."""

    __slots__ = ("_orig", "_args", "_kwargs", "_inner")

    def __init__(self, orig, *args, **kwargs):
        self._orig = orig
        self._args = args
        self._kwargs = kwargs
        self._inner = None

    async def __aenter__(self):
        self._inner = self._orig(*self._args, **self._kwargs)
        try:
            return await asyncio.wait_for(self._inner.__aenter__(), ACQUIRE_TIMEOUT)
        except asyncio.TimeoutError:
            log.error("[DB-GUARD] pool.acquire() timed out after %.0fs", ACQUIRE_TIMEOUT)
            try:
                await self._inner.__aexit__(None, None, None)
            except Exception:
                pass
            raise

    async def __aexit__(self, exc_type, exc, tb):
        if self._inner is None:
            return False
        try:
            return await self._inner.__aexit__(exc_type, exc, tb)
        except Exception:
            return False


def install(pool) -> None:
    """Wrap `pool.acquire()` with a timeout and start the watchdog."""
    if pool is None or getattr(pool, "_db_guard_installed", False):
        return
    try:
        orig = pool.acquire
        pool._db_guard_orig_acquire = orig

        def _acquire(*args, **kwargs):
            return _TimeoutAcquireCtx(orig, *args, **kwargs)

        pool.acquire = _acquire
        pool._db_guard_installed = True
        log.info("[DB-GUARD] acquire timeout installed (%.0fs)", ACQUIRE_TIMEOUT)
    except Exception as exc:
        log.warning("[DB-GUARD] install failed: %s", exc)
        return
    ensure_watchdog()


async def _reset_pool() -> None:
    """Drop the wedged pool so init_db() rebuilds it."""
    try:
        from bot import database as _db
    except Exception:
        return
    old = getattr(_db, "pool", None)
    try:
        _db.pool = None
    except Exception:
        return
    log.error("[DB-GUARD] resetting wedged DB pool")
    if old is not None:
        try:
            await asyncio.wait_for(old.close(), 10.0)
        except Exception:
            try:
                old.terminate()
            except Exception:
                pass


async def _watchdog() -> None:
    global _consecutive_fails
    while True:
        await asyncio.sleep(WATCHDOG_INTERVAL)
        try:
            from bot import database as _db
            pool = getattr(_db, "pool", None)
            if pool is None:
                continue
            t0 = time.time()
            ok = False
            try:
                async with pool.acquire() as conn:
                    await asyncio.wait_for(conn.fetchval("SELECT 1"), PING_TIMEOUT)
                ok = True
            except Exception as exc:
                log.warning("[DB-GUARD] ping failed: %s: %s", type(exc).__name__, exc)
            if ok:
                _consecutive_fails = 0
                continue
            _consecutive_fails += 1
            log.warning("[DB-GUARD] consecutive ping failures: %d/%d", _consecutive_fails, FAILS_BEFORE_RESET)
            if _consecutive_fails >= FAILS_BEFORE_RESET:
                _consecutive_fails = 0
                await _reset_pool()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            log.warning("[DB-GUARD] watchdog error: %s", exc)


def ensure_watchdog() -> None:
    global _watchdog_task
    try:
        if _watchdog_task is not None and not _watchdog_task.done():
            return
        loop = asyncio.get_running_loop()
        _watchdog_task = loop.create_task(_watchdog())
        log.info("[DB-GUARD] watchdog started (every %.0fs)", WATCHDOG_INTERVAL)
    except RuntimeError:
        # No running loop yet; install() will be called again later.
        pass
    except Exception as exc:
        log.warning("[DB-GUARD] watchdog start failed: %s", exc)
