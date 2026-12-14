"""Lightweight JSON file store living on the Render instance disk.

Purpose
-------
Keep Neon slim: only essential per-user fields live in Postgres
(yaqoot balance, active flags, settings, profile rotation, sessions).
Anything bulky or rarely-touched — base64 banners, thumbnails, enemy
lists, curse lists — lives here instead, in a single JSON file on the
Render local disk.

Design
------
- Single file: $DATA_DIR/local_store.json (default ./data)
- Atomic writes (write to .tmp then os.replace) so a crash can't corrupt.
- In-process cache, flushed on write.
- Namespaced via dotted keys: "banner:7099566033", "enemies:7099566033".
- Works even when Neon is down (independent of the DB pool).

Limitations
-----------
Render's free disk is ephemeral across *redeploys*. If you need true
persistence of banners across deploys, mount a Render Disk and set
DATA_DIR to the mount path.
"""
import asyncio
import json
import logging
import os
import tempfile

log = logging.getLogger("bot.local_store")

_DATA_DIR = os.getenv("DATA_DIR", "./data")
_FILE = os.path.join(_DATA_DIR, "local_store.json")
_CACHE = None
_LOCK = asyncio.Lock()


def _load():
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    try:
        os.makedirs(_DATA_DIR, exist_ok=True)
    except Exception as e:
        log.warning(f"[local_store] mkdir failed: {e}")
    try:
        with open(_FILE, "r", encoding="utf-8") as f:
            _CACHE = json.load(f) or {}
    except FileNotFoundError:
        _CACHE = {}
    except Exception as e:
        log.warning(f"[local_store] read failed ({e}); starting empty")
        _CACHE = {}
    return _CACHE


def _save():
    try:
        os.makedirs(_DATA_DIR, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=_DATA_DIR, prefix="store_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(_CACHE or {}, f, ensure_ascii=False)
            os.replace(tmp, _FILE)
        except Exception:
            try:
                os.unlink(tmp)
            except Exception:
                pass
            raise
    except Exception as e:
        log.warning(f"[local_store] write failed: {e}")


async def get(key, default=None):
    async with _LOCK:
        data = _load()
        return data.get(key, default)


async def set(key, value):
    async with _LOCK:
        data = _load()
        data[key] = value
        _save()


async def delete(key):
    async with _LOCK:
        data = _load()
        if key in data:
            data.pop(key, None)
            _save()


async def all_keys(prefix=""):
    async with _LOCK:
        data = _load()
        return [k for k in data.keys() if k.startswith(prefix)]
