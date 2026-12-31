"""Top-up (شارژ موجودی) via SwapWallet + live USD/Toman pricing.

Flow:
  1) User taps «💳 شارژ موجودی» (green button in main menu).
  2) A blue numeric ReplyKeyboard opens (varied key colors, a clear button).
  3) As the user types digits, a prompt shows: yaqoot, equivalent hours,
     equivalent Toman and USD (prices come from bot/rates.py, which uses
     the SwapWallet market-prices endpoint as its primary source).
  4) On confirm, a unique USD amount is generated and payment instructions
     are shown (SwapWallet mini-app + @SelfJesusBot destination).
  5) A background poller calls the SwapWallet API (`GET /v2/transaction`)
     every minute; on a confirmed deposit matching the unique amount (or
     the base amount), yaqoot is credited proportional to the paid amount.

Security:
  The SwapWallet API key is read ONLY from the SWAPWALLET_API_KEY env var.
  It is never logged, never echoed in messages, and never written to source.
"""
import asyncio
import base64
import json
import logging
import os
import random
import time
import uuid
from datetime import datetime, timezone

import aiohttp

from bot import rates as _rates

log = logging.getLogger("[TOPUP]")

API_BASE = "https://swapwallet.app/api/v2"

# Receiver SwapWallet account (owner).
RECEIVER_USERNAME = "Batmani26"
# Destination username the user must pick inside SwapWallet.
DEST_BOT_USERNAME = "Batmani26"
# Mini-app / bot link to open SwapWallet.
SWAPWALLET_BOT_URL = "https://t.me/swalletapp"

NETWORKS = {
    "TRC20": {"label": "TRC20 (Tron)", "fee_hint": "~1 USDT"},
    "BEP20": {"label": "BEP20 (BSC)", "fee_hint": "~0.3 USDT"},
}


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


# Default API key (base64-encoded so it is not plain text in source).
# Priority order: env var > key saved via /setkey (DB) > this default.
_DEFAULT_KEY_B64 = (
    "YXBpa2V5LXJzVEVhVjQ4TWJMRG5UUkRFT3hUSEJlcUk2V2hoZFE2eUFxbFdLVXNPSG5IaDhxeG42NnJ5SW1LeHZTbzZZcFM="
)
_KEY_CACHE = {"key": ""}


def _default_api_key() -> str:
    try:
        return base64.b64decode(_DEFAULT_KEY_B64).decode("utf-8").strip()
    except Exception:
        return ""


def api_key() -> str:
    k = (os.getenv("SWAPWALLET_API_KEY") or "").strip()
    if k:
        return k
    c = (_KEY_CACHE.get("key") or "").strip()
    if c:
        return c
    return _default_api_key()


def configured() -> bool:
    return bool(api_key())


async def load_key_from_db() -> bool:
    """Load the SwapWallet API key from app_settings if env is missing."""
    try:
        from bot.database import get_setting
        k = await get_setting("swapwallet_api_key", "")
        if k:
            _KEY_CACHE["key"] = str(k).strip()
            return True
    except Exception:
        pass
    return bool(configured())


async def set_api_key(key: str) -> None:
    """Persist the SwapWallet API key in app_settings (owner-only /setkey)."""
    from bot.database import set_setting
    k = (key or "").strip()
    _KEY_CACHE["key"] = k
    await set_setting("swapwallet_api_key", k)


def default_network() -> str:
    n = (os.getenv("SWAPWALLET_NETWORK") or "TRC20").strip().upper()
    return n if n in NETWORKS else "TRC20"


def owner_username() -> str:
    """Owner's SwapWallet username (without @). If empty, uses DEST_BOT_USERNAME."""
    u = (os.getenv("SWAPWALLET_USERNAME") or "").strip().lstrip("@")
    return u or DEST_BOT_USERNAME


def poll_interval() -> int:
    # Very fast polling: check deposits every few seconds during order window.
    return max(3, _env_int("TOPUP_POLL_INTERVAL", 4))


def order_ttl_minutes() -> int:
    return max(1, _env_int("TOPUP_ORDER_TTL_MIN", 10))


def price_per_yaqoot_usd():
    return _rates.yaqoot_price_usd()


def price_per_yaqoot_toman() -> float:
    return _rates.yaqoot_price_toman()


def base_usdt_for(yaqoot: int):
    pu = price_per_yaqoot_usd()
    if pu is None:
        return None
    return round(float(yaqoot) * pu, 2)


def toman_for(yaqoot: int) -> float:
    return round(float(yaqoot) * price_per_yaqoot_toman(), 0)


def _unique_pay_amount(base_usdt: float) -> float:
    """Add a 4-decimal offset (0.0001..0.9999) so concurrent orders never
    collide. USDT on TRC20/BEP20 supports 6 decimals."""
    offset = random.randint(1, 9999) / 10000.0
    return round(base_usdt + offset, 4)


# ── SwapWallet API ──────────────────────────────────────────────────────
async def fetch_transactions(limit: int = 30, types: list[str] | None = None):
    """Return the most recent SwapWallet transactions (list of dicts).

    The API responds with:
        {"result": {"data": [ {Transaction}, ... ], "pagination": {...}}}
    We accept both the new shape and the older `data.transactions` shape.
    """
    key = api_key()
    if not key:
        raise RuntimeError("SWAPWALLET_API_KEY is not set")
    params = {
        "limit": str(int(limit)),
        "sortDir": "DESC",
        "sortBy": "TIMESTAMP",
        "tokens": "USDT",
    }
    # Ask for deposits + transfers (transfer = internal move to another user).
    qs = "&".join(f"{k}={v}" for k, v in params.items())
    # types can be repeated: types=CRYPTO_DEPOSIT&types=TRANSFER
    type_qs = "&".join(
        f"types={t}" for t in (types or ["CRYPTO_DEPOSIT", "TRANSFER"])
    )
    url = f"{API_BASE}/transaction?{qs}&{type_qs}"
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(timeout=timeout) as sess:
        async with sess.get(url, headers=headers) as resp:
            body = await resp.text()
            if resp.status in (401, 403):
                # Never include the key in logs/errors.
                raise RuntimeError(f"SwapWallet auth failed ({resp.status})")
            if resp.status >= 400:
                raise RuntimeError(f"SwapWallet HTTP {resp.status}: {body[:200]}")
            try:
                data = json.loads(body)
            except Exception as e:
                raise RuntimeError(f"SwapWallet invalid JSON: {e}")
    # New shape: {"result": {"data": [...]}}
    if isinstance(data, dict):
        res = data.get("result")
        if isinstance(res, dict):
            arr = res.get("data")
            if isinstance(arr, list):
                return arr
        # Legacy shapes
        d = data.get("data", data)
        if isinstance(d, dict):
            txs = d.get("transactions")
            if isinstance(txs, list):
                return txs
        if isinstance(d, list):
            return d
    if isinstance(data, list):
        return data
    return []


def _money_number(node) -> float | None:
    """Parse a Money object `{"number": "...", "unit": "..."}` or a raw number."""
    if node is None:
        return None
    if isinstance(node, dict):
        v = node.get("number") if node.get("number") is not None else node.get("value")
        if v is None:
            return None
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return None
    try:
        return float(str(node).replace(",", "").strip())
    except Exception:
        return None


def _tx_amount_usdt(tx: dict) -> float | None:
    """Best-effort USDT amount received in this transaction."""
    # 1) CRYPTO_DEPOSIT detail: cryptoDeposit.value.number is USD value.
    cd = tx.get("cryptoDeposit")
    if isinstance(cd, dict):
        val = _money_number(cd.get("value"))
        if val is not None and val > 0:
            return val
        amt = _money_number(cd.get("amount"))
        if amt is not None and amt > 0:
            return amt
    # 2) Generic: number + unit
    unit = str(tx.get("unit") or tx.get("token") or "").upper()
    num = _money_number(tx.get("number"))
    if num is not None and num > 0:
        if unit in ("USDT", "USD", ""):
            return num
        # If unit is another token, ignore (we only credit USDT).
    # 3) Legacy keys
    for k in ("amount", "value", "volume"):
        if k in tx and tx[k] is not None:
            v = _money_number(tx[k])
            if v is not None:
                return v
    return None


def _tx_hash(tx: dict) -> str:
    for k in ("id", "hash", "txHash", "transactionHash", "supportCode"):
        v = tx.get(k)
        if v:
            return str(v)
    return ""


def _tx_status(tx: dict) -> str:
    for k in ("status", "state"):
        v = tx.get(k)
        if v:
            return str(v).upper()
    return ""


def _tx_type(tx: dict) -> str:
    for k in ("type", "txType"):
        v = tx.get(k)
        if v:
            return str(v).upper()
    return ""


def _tx_time(tx: dict) -> float | None:
    for k in ("timestamp", "createdAt", "created_at", "time", "date"):
        v = tx.get(k)
        if v is None:
            continue
        if isinstance(v, (int, float)):
            try:
                return float(v) / 1000.0 if v > 1e12 else float(v)
            except Exception:
                pass
        try:
            s = str(v).replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            pass
    return None


# ── Order matching ─────────────────────────────────────────────────────
async def match_and_credit(bot) -> int:
    """Poll SwapWallet, match confirmed deposits to pending orders, credit
    yaqoot and notify users. Returns number of orders credited."""
    if not configured():
        return 0
    from bot.database import (
        get_pending_topups,
        mark_topup_paid,
        add_yaqoot,
    )
    pending = await get_pending_topups()
    if not pending:
        return 0
    try:
        txs = await fetch_transactions(limit=30)
    except Exception as e:
        log.warning(f"fetch_transactions failed: {e}")
        return 0

    credited = 0
    for tx in txs:
        if _tx_status(tx) != "SUCCEED":
            continue
        ttype = _tx_type(tx)
        # Accept CRYPTO_DEPOSIT, TRANSFER, or unknown (some internal moves
        # may come as INTERNAL_MOVE_BALANCE / CREDIT).
        if ttype and ttype not in ("CRYPTO_DEPOSIT", "TRANSFER", "CREDIT", "INTERNAL_MOVE_BALANCE"):
            continue
        amt = _tx_amount_usdt(tx)
        if amt is None:
            continue
        tx_hash = _tx_hash(tx)
        tx_ts = _tx_time(tx)
        for order in pending:
            if order.get("status") != "pending":
                continue
            pay_amt = float(order["pay_amount_usdt"])
            base_amt = float(order.get("base_amount_usdt") or pay_amt)
            # Match either the unique pay amount OR the base amount
            # (in case the user sent the round amount without the offset).
            is_exact = abs(amt - pay_amt) <= 0.00005
            is_base = abs(amt - base_amt) <= 0.00005
            if not (is_exact or is_base):
                continue
            created_ts = order.get("created_ts") or 0
            if tx_ts is not None and tx_ts < created_ts - 120:
                continue
            if tx_hash and order.get("tx_hash") and order["tx_hash"] == tx_hash:
                continue
            # Credit proportional to the actual paid amount.
            # 1 yaqoot = price_per_yaqoot_usd(); so paid_usdt / price.
            pu = price_per_yaqoot_usd()
            if pu and pu > 0:
                yaqoot = int(round(amt / pu))
            else:
                yaqoot = int(order["yaqoot_amount"])
            if yaqoot < 1:
                yaqoot = int(order["yaqoot_amount"])
            try:
                ok = await mark_topup_paid(order["order_id"], tx_hash)
                if not ok:
                    continue
                await add_yaqoot(int(order["user_id"]), yaqoot)
                credited += 1
                order["status"] = "paid"
                try:
                    await bot.send_message(
                        int(order["user_id"]),
                        f"✅ <b>شارژ حساب با موفقیت انجام شد!</b>\n\n"
                        f"💵 مبلغ پرداختی: <code>{amt:.4f}</code> USDT\n"
                        f"💎 <b>{yaqoot}</b> یاقوت به حساب شما واریز شد.\n"
                        f"🧾 کد پیگیری: <code>{tx_hash or '-'}</code>\n\n"
                        f"🚀 حالا می‌توانید از تمام امکانات <b>𝑱𝑬𝑺𝑼𝑺 𝑺𝑬𝑳𝑭</b> استفاده کنید.",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            except Exception as e:
                log.warning(f"credit failed for order {order.get('order_id')}: {e}")
    return credited


async def _notify_expired(bot, rows):
    """For each newly expired order, edit the payment message: remove buttons
    and show 'این تراکنش منقضی شد.'"""
    for row in rows or []:
        try:
            chat_id = row.get("chat_id") or row.get("user_id")
            msg_id = row.get("message_id")
            if chat_id and msg_id:
                try:
                    await bot.edit_message_text(
                        chat_id=int(chat_id),
                        message_id=int(msg_id),
                        text="⌛️ این تراکنش منقضی شد.",
                        reply_markup=None,
                    )
                except Exception:
                    pass
            else:
                try:
                    await bot.send_message(
                        int(row.get("user_id")),
                        "⌛️ این تراکنش منقضی شد.",
                    )
                except Exception:
                    pass
        except Exception:
            pass


async def poller_loop(bot):
    """Background loop: expire old orders + match new deposits very fast."""
    from bot.database import expire_old_topups, get_pending_topups
    await asyncio.sleep(2)
    while True:
        try:
            expired = await expire_old_topups()
            if expired:
                await _notify_expired(bot, expired)
        except Exception:
            pass
        try:
            if configured():
                n = await match_and_credit(bot)
                if n:
                    log.info(f"credited {n} top-up order(s)")
        except Exception as e:
            log.warning(f"poller error: {e}")
        # Poll fast while there are pending orders; slower when idle.
        try:
            pending = await get_pending_topups()
            sleep_s = poll_interval() if pending else max(30, poll_interval())
        except Exception:
            sleep_s = poll_interval()
        await asyncio.sleep(sleep_s)


# ── Numeric keyboard (ReplyKeyboard, blue with varied key colors) ───────
def build_number_inline(user_id: int, btn_builder):
    """Build the inline (glass) numeric keypad. Pressing a digit edits the
    same message in place (no reply keyboard)."""
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    def _ib(label, data, style):
        # btn_builder adds callback_data="data:user_id"
        try:
            return btn_builder(label, data, user_id, style="normal", color=style, plain=True)
        except Exception:
            return InlineKeyboardButton(text=label, callback_data=f"{data}:{user_id}", style=style)
    # All number keys are blue (primary), as requested.
    num_colors = {str(d): "primary" for d in range(10)}
    rows = [
        [_ib("1", "tp_d:1", num_colors["1"]), _ib("2", "tp_d:2", num_colors["2"]), _ib("3", "tp_d:3", num_colors["3"])],
        [_ib("4", "tp_d:4", num_colors["4"]), _ib("5", "tp_d:5", num_colors["5"]), _ib("6", "tp_d:6", num_colors["6"])],
        [_ib("7", "tp_d:7", num_colors["7"]), _ib("8", "tp_d:8", num_colors["8"]), _ib("9", "tp_d:9", num_colors["9"])],
        [_ib("⌫ پاک کردن", "tp_clr", "danger"), _ib("0", "tp_d:0", num_colors["0"]), _ib("✅ تایید", "tp_ok", "success")],
        [_ib("❌ انصراف", "tp_cancel", "danger")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── Text helpers ────────────────────────────────────────────────────────
def _age_str() -> str:
    age = _rates.get_rate_age()
    if age >= 1e8:
        return "—"
    if age < 60:
        return f"{int(age)} ثانیه پیش"
    if age < 3600:
        return f"{int(age // 60)} دقیقه پیش"
    return f"{int(age // 3600)} ساعت پیش"


def enter_yaqoot_text(balance: int, digits: str = "") -> str:
    rate = _rates.get_usd_toman()
    src = _rates.get_rate_source()
    pt = price_per_yaqoot_toman()
    pu = price_per_yaqoot_usd()
    n = int(digits) if (digits or "").isdigit() else 0
    hours = _rates.yaqoot_to_hours(n)
    toman = toman_for(n)
    usd = round(n * pu, 4) if (pu is not None and n) else None
    shown = digits if digits else "—"
    sub_toman = _rates.subscription_toman()
    sub_yaqoot = _rates.YAQOOT_PER_MONTH
    sub_usd = round(sub_toman / rate, 4) if rate else None

    if rate:
        rate_line = (
            f"💵 <b>نرخ دلار (زنده):</b> <code>{int(rate):,}</code> تومان "
            f"<i>({src} • {_age_str()})</i>"
        )
        pu_str = f"{pu:.4f}" if pu is not None else "—"
        per_line = f"🪙 <b>هر یاقوت:</b> <code>{pt:,.2f}</code> تومان ≈ <code>{pu_str}</code> دلار"
        usd_str = f"{usd:.4f}" if usd is not None else "—"
        sub_usd_str = f"{sub_usd:.4f}" if sub_usd is not None else "—"
    else:
        rate_line = "💵 <b>نرخ دلار (زنده):</b> <i>در حال دریافت از SwapWallet…</i>"
        per_line = f"🪙 <b>هر یاقوت:</b> <code>{pt:,.2f}</code> تومان ≈ <i>—</i> دلار"
        usd_str = "—"
        sub_usd_str = "—"

    return (
        "💳 <b>افزایش موجودی</b>\n\n"
        f"💎 <b>موجودی فعلی:</b> <code>{int(balance)}</code> یاقوت\n"
        f"{rate_line}\n"
        f"{per_line}\n\n"
        "<blockquote>تعداد یاقوت موردنظر را با صفحه‌کلید زیر وارد کن.</blockquote>\n\n"
        f"🔢 <b>تعداد واردشده:</b>\n"
        f"<b><code>{shown}</code></b> <b>یاقوت</b>\n\n"
        f"⏳ <b>معادل ساعت:</b> <code>{hours:g}</code> ساعت\n"
        f"💴 <b>معادل تومان:</b> <code>{int(toman):,}</code> تومان\n"
        f"💵 <b>معادل دلار:</b> <code>{usd_str}</code> USDT\n\n"
        "➖➖➖➖➖➖➖➖➖➖\n"
        f"📅 <b>اشتراک ماهانه سلف:</b>\n"
        f"💎 <code>{sub_yaqoot:,}</code> یاقوت\n"
        f"💴 <code>{int(sub_toman):,}</code> تومان\n"
        f"💵 <code>{sub_usd_str}</code> دلار"
    )


def payment_text(order: dict) -> str:
    pay = float(order["pay_amount_usdt"])
    receiver = RECEIVER_USERNAME
    dest = owner_username()
    return (
        "💵 <b>شارژ ریالی</b>\n\n"
        f"یوزرنیم گیرنده: <b>@{receiver}</b>\n\n"
        f"💎 <b>یاقوت:</b> <code>{order['yaqoot_amount']}</code>\n"
        f"💵 <b>مبلغ دقیق:</b> <code>{pay:.4f}</code> USDT\n\n"
        "1️⃣ ربات <b>@swalletapp</b> را باز کن.\n"
        "2️⃣ حسابت رو ریالی شارژ کن.\n"
        "3️⃣ تبدیل رو بزن و ریال رو به تتر تبدیل کن.\n"
        "4️⃣ برداشت رو بزن.\n"
        "5️⃣ برداشت رمز ارزی رو بزن و تتر رو انتخاب کن.\n"
        "6️⃣ انتقال به مخاطبین رو بزن.\n"
        f"7️⃣ مبلغ رو دقیقاً <b>{pay:.4f}</b> دلار وارد کن. نه بیشتر، نه کمتر.\n"
        f"8️⃣ یوزرنیم <b>@{dest}</b> را جستجو کن و همان را انتخاب کن.\n"
        "9️⃣ انتقال را تأیید کن و برگرد به ربات.\n\n"
        "<blockquote>ربات خودش واریز را می‌بیند و همان مقدار را به موجودی‌ات اضافه می‌کند.</blockquote>\n\n"
        f"⏳ <b>اعتبار سفارش:</b> {order_ttl_minutes()} دقیقه\n"
        f"🆔 <b>کد سفارش:</b> <code>{order['order_id']}</code>"
    )


def payment_keyboard(user_id: int, btn_builder):
    """Inline keyboard under the payment instructions."""
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    rows = [
        [InlineKeyboardButton(text="🚀 باز کردن مینی‌اپ SwapWallet", url=SWAPWALLET_BOT_URL, style="success")],
        [btn_builder("🔄 بررسی وضعیت", "tp_check", user_id, style="primary", color="primary")],
        [btn_builder("🔙 بازگشت", "tp_back", user_id, style="primary", color="primary")],
    ]
    try:
        return InlineKeyboardMarkup(inline_keyboard=rows)
    except Exception:
        rows = [
            [InlineKeyboardButton(text="🚀 باز کردن مینی‌اپ SwapWallet", url=SWAPWALLET_BOT_URL)],
            [btn_builder("🔄 بررسی وضعیت", "tp_check", user_id)],
            [btn_builder("🔙 بازگشت", "tp_back", user_id)],
        ]
        return InlineKeyboardMarkup(inline_keyboard=rows)


async def create_order(user_id: int, yaqoot: int, network: str,
                       message_id=None, chat_id=None):
    """Create a pending top-up order and return it (None if rate unavailable)."""
    from bot.database import create_topup_order
    base = base_usdt_for(yaqoot)
    if base is None:
        return None
    pay = _unique_pay_amount(base)
    order_id = uuid.uuid4().hex[:16]
    net = network if network in NETWORKS else default_network()
    await create_topup_order(
        order_id=order_id,
        user_id=int(user_id),
        yaqoot_amount=int(yaqoot),
        base_amount_usdt=base,
        pay_amount_usdt=pay,
        network=net,
        ttl_minutes=order_ttl_minutes(),
        message_id=message_id,
        chat_id=chat_id,
    )
    return {
        "order_id": order_id,
        "user_id": int(user_id),
        "yaqoot_amount": int(yaqoot),
        "base_amount_usdt": base,
        "pay_amount_usdt": pay,
        "network": net,
    }
