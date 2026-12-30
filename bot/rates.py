"""Live USD→Toman exchange rate + yaqoot pricing.

The primary source is the official SwapWallet market-prices endpoint:
    GET https://swapwallet.app/api/v1/market/prices
which returns a map of pairs such as "USDT/IRT": "272400" (Toman per 1 USDT).
No API key is required, but we send the configured key when available.

Fallbacks: TGJU free-market JSON, then open.er-api.com.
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
    USD_TOMAN_FALLBACK      Fallback rate if all sources fail (default 100000)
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
    return max(30, _env_int("USD_RATE_POLL_INTERVAL", 60))


def fallback_rate() -> float:
    return _env_float("USD_TOMAN_FALLBACK", 100000.0)


def get_usd_toman() -> float:
    """Return the latest USD->Toman rate (cached; fallback if not fetched yet)."""
    r = _CACHE.get("rate")
    return float(r) if r else fallback_rate()


def get_rate_source() -> str:
    return _CACHE.get("source") or "fallback"


def get_rate_age() -> float:
    ts = _CACHE.get("ts") or 0.0
    return max(0.0, time.time() - ts) if ts else 1e9


def toman_to_usd(toman: float) -> float:
    rate = get_usd_toman()
    if rate <= 0:
        return 0.0
    return round(float(toman) / rate, 4)


def yaqoot_price_toman() -> float:
    return toman_per_yaqoot()


def yaqoot_price_usd() -> float:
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
    """Primary source: SwapWallet public market prices (USDT/IRT)."""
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


async def _fetch_tgju(sess) -> float | None:
    for host in ("call1.tgju.org", "call2.tgju.org", "call3.tgju.org", "call.tgju.org"):
        d = await _fetch_json(sess, f"https://{host}/ajax.json", timeout=10.0)
        if not isinstance(d, dict):
            continue
        cur = d.get("current") or {}
        node = cur.get("price_dollar_rl")
        p = node.get("p") if isinstance(node, dict) else None
        if p:
            try:
                rial = float(str(p).replace(",", ""))
                return round(rial / 10.0, 0)
            except Exception:
                continue
    return None


async def _fetch_open_er_api(sess) -> float | None:
    d = await _fetch_json(sess, "https://open.er-api.com/v6/latest/USD")
    if not isinstance(d, dict):
        return None
    irr = (d.get("rates") or {}).get("IRR")
    if not irr:
        return None
    try:
        return round(float(irr) / 10.0, 0)
    except Exception:
        return None


async def refresh_rate() -> float | None:
    """Fetch a fresh USD->Toman rate from available sources and cache it."""
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as sess:
        # Run all sources in parallel; prefer SwapWallet > TGJU > open.er-api.
        sw_task = asyncio.create_task(_fetch_swapwallet(sess))
        tg_task = asyncio.create_task(_fetch_tgju(sess))
        er_task = asyncio.create_task(_fetch_open_er_api(sess))
        sw_rate = tg_rate = er_rate = None
        try:
            sw_rate = await sw_task
        except Exception:
            pass
        try:
            tg_rate = await tg_task
        except Exception:
            pass
        try:
            er_rate = await er_task
        except Exception:
            pass
    rate = None
    source = ""
    if sw_rate and sw_rate > 1000:
        rate, source = sw_rate, "swapwallet"
    elif tg_rate and tg_rate > 1000:
        rate, source = tg_rate, "tgju"
    elif er_rate and er_rate > 1000:
        rate, source = er_rate, "open.er-api"
    if rate:
        _CACHE["rate"] = float(rate)
        _CACHE["ts"] = time.time()
        _CACHE["source"] = source
        log.info(f"USD->Toman updated: {int(rate):,} ({source})")
        return float(rate)
    log.warning("USD->Toman refresh failed; keeping previous rate")
    return None


async def rates_loop():
    """Background loop: refresh the USD rate every minute."""
    await asyncio.sleep(3)
    while True:
        try:
            await refresh_rate()
        except Exception as e:
            log.warning(f"rates_loop error: {e}")
        await asyncio.sleep(poll_interval())
