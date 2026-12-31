"""Live USD→Toman exchange rate + yaqoot pricing.

The ONLY rate source is the official SwapWallet market-prices endpoint:
    GET https://swapwallet.app/api/v1/market/prices
which returns a map of pairs such as "USDT/IRT": "272400" (Toman per 1 USDT).
No API key is required for this endpoint, but we send the configured key
when available.

The rate is refreshed every minute and cached in memory.

Pricing model:
    Monthly selfbot subscription = 60,000 toman (default).
    Each hour of selfbot costs 2 yaqoot; a 30-day month = 720 hours
    -> 1440 yaqoot per month.
    => 1 yaqoot = 60,000 / 1440 ≈ 41.67 toman (constant).
    => USD price of 1 yaqoot = 41.67 / (live USD->Toman rate).

Env:
    SUBSCRIPTION_TOMAN      Monthly subscription in toman (default 60000)
    USD_RATE_POLL_INTERVAL  Seconds between rate refreshes (default 60)
    USD_TOMAN_FALLBACK      Fallback rate if SwapWallet API fails (default 100000)
"""
import asyncio
import json
import logging
import os
import time

import aiohttp

log = logging.getLogger("[RATES]")

# In-memory cache: {"rate": float, "ts": float, "source": str}
_CACHE = {"rate": None, "ts": 0.0, "source": ""}

# 30 days * 24 hours * 2 yaqoot/hour = 1440 yaqoot per monthly subscription
YAQOOT_PER_MONTH = 720 * 2

SWAPWALLET_PRICES_URL = "https://swapwallet.app/api/v1/market/prices"


def _env_float(name: str, default: float) -> float:
    try:
        raw = (os.getenv(name) or "").strip()
        return float(raw) if raw else default
    except Exception:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        raw = (os.getenv(name) or "").strip()
        return int(raw) if raw else default
    except Exception:
        return default


def subscription_toman() -> float:
    return _env_float("SUBSCRIPTION_TOMAN", 60000.0)


def toman_per_yaqoot() -> float:
    """Constant Toman price of 1 yaqoot derived from the monthly plan."""
    return round(subscription_toman() / YAQOOT_PER_MONTH, 4)


def poll_interval() -> int:
    # Very fast live updates (default every 5 seconds).
    return max(5, _env_int("USD_RATE_POLL_INTERVAL", 5))


def get_usd_toman():
    """Return the latest USD->Toman rate from SwapWallet, or None if not yet fetched."""
    r = _CACHE.get("rate")
    return float(r) if r else None


def get_rate_source() -> str:
    return _CACHE.get("source") or "—"


def get_rate_age() -> float:
    ts = _CACHE.get("ts") or 0.0
    return max(0.0, time.time() - ts) if ts else 1e9


def get_rate_ts() -> float:
    return float(_CACHE.get("ts") or 0.0)


def toman_to_usd(toman: float):
    rate = get_usd_toman()
    if not rate or rate <= 0:
        return None
    return round(float(toman) / rate, 4)


def yaqoot_price_toman() -> float:
    return toman_per_yaqoot()


def yaqoot_price_usd():
    return toman_to_usd(toman_per_yaqoot())


def yaqoot_to_hours(yaqoot: int) -> float:
    """Each hour costs 2 yaqoot -> hours = yaqoot / 2."""
    return float(yaqoot) / 2.0


async def _fetch_json(sess: aiohttp.ClientSession, url: str, timeout: float = 12.0, headers: dict | None = None):
    try:
        async with sess.get(url, timeout=aiohttp.ClientTimeout(total=timeout), headers=headers or {}) as resp:
            if resp.status >= 400:
                return None
            txt = await resp.text()
            return json.loads(txt)
    except Exception as e:
        log.debug(f"fetch failed {url}: {e}")
        return None


async def _fetch_swapwallet(sess) -> float | None:
    """SwapWallet public market prices -> USDT/IRT (Toman per 1 USDT)."""
    headers = {"Accept": "application/json"}
    key = (os.getenv("SWAPWALLET_API_KEY") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    d = await _fetch_json(sess, SWAPWALLET_PRICES_URL, timeout=12.0, headers=headers)
    if not isinstance(d, dict):
        return None
    res = d.get("result")
    if not isinstance(res, dict):
        return None
    raw = res.get("USDT/IRT")
    if raw is None:
        return None
    try:
        return round(float(str(raw).replace(",", "").strip()), 0)
    except Exception:
        return None


async def refresh_rate() -> float | None:
    """Fetch a fresh USD->Toman rate from the SwapWallet API only."""
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as sess:
        sw_rate = None
        try:
            sw_rate = await _fetch_swapwallet(sess)
        except Exception:
            sw_rate = None
    rate = None
    source = ""
    if sw_rate and sw_rate > 1000:
        rate, source = sw_rate, "swapwallet"
    if rate:
        _CACHE["rate"] = float(rate)
        _CACHE["ts"] = time.time()
        _CACHE["source"] = source
        log.info(f"USD->Toman updated: {int(rate):,} ({source})")
        return float(rate)
    log.warning("SwapWallet rate refresh failed; keeping previous rate")
    return None


async def rates_loop():
    """Background loop: refresh the USD rate from SwapWallet very frequently."""
    await asyncio.sleep(1)
    while True:
        try:
            await refresh_rate()
        except Exception as e:
            log.warning(f"rates_loop error: {e}")
        await asyncio.sleep(poll_interval())
