import asyncio
import logging
import traceback
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError

import os
from dotenv import load_dotenv
load_dotenv()

def _get_proxy():
    p = (os.getenv("TG_PROXY", "") or "").strip()
    if not p:
        return None
    try:
        from urllib.parse import urlparse
        u = urlparse(p)
        if not u.hostname or not u.port:
            return None
        return (u.scheme, u.hostname, u.port, True, u.username, u.password)
    except Exception:
        return None


def _login_client_kwargs():
    """Build Telethon client kwargs incl. MTProxy support from proxy_pool.

    Mirrors selfbot/client.py so login (send_code) works on DPI-blocked hosts
    where only MTProto proxies pass (the login client otherwise uses direct
    MTProto and fails with IncompleteReadError: 0 bytes read).
    """
    kwargs = {"connection_retries": 5, "request_retries": 5, "timeout": 20}
    # 1) MTProxy from TG_PROXY or pool
    mtproxy = None
    try:
        from selfbot.client import _parse_mtproxy
        _tp = (os.getenv("TG_PROXY", "") or "").strip()
        mtproxy = _parse_mtproxy(_tp)
        if mtproxy is None:
            try:
                from selfbot.proxy_pool import get_next_proxy
                _pl = get_next_proxy()
                if _pl:
                    mtproxy = _parse_mtproxy(_pl)
            except Exception:
                pass
        if mtproxy is not None:
            try:
                from telethon.network import ConnectionTcpMTProxyRandomizedIntermediate
                kwargs["connection"] = ConnectionTcpMTProxyRandomizedIntermediate
            except Exception:
                pass
            kwargs["proxy"] = mtproxy
            logging.info("[LOGIN] Using MTProto proxy %s:%s", mtproxy[0], mtproxy[1])
            return kwargs
    except Exception as _me:
        logging.debug("[LOGIN] mtproxy setup failed: %s", _me)
    # 2) HTTP/SOCKS proxy from TG_PROXY
    proxy = _get_proxy()
    if proxy:
        kwargs["proxy"] = proxy
        logging.info(f"[LOGIN] Using proxy {proxy[0]}://{proxy[1]}:{proxy[2]}")
    else:
        logging.info("[LOGIN] No proxy configured (direct connection)")
    return kwargs

# Read API credentials from environment (never hardcode secrets)
_api_id_raw = (os.getenv("API_ID") or "").strip()
API_ID = int(_api_id_raw) if _api_id_raw.isdigit() else 0
API_HASH = os.getenv("API_HASH", "")
if not API_ID or not API_HASH:
    # Do NOT raise at import time: bot.main imports this module, and a missing
    # API_ID/API_HASH would otherwise kill the whole management bot import
    # (mgmt_bot.ok=false) even when the selfbot could still run. The functions
    # below already check these values and return a clear error message.
    import logging as _lg
    _lg.getLogger("login").error("API_ID / API_HASH missing. Fill them in .env")

# Default for forcing SMS delivery of login codes. Cloud/datacenter IPs (Render,
# Heroku, ...) are often silently ignored by Telegram when requesting a code;
# force_sms=True asks Telegram to deliver the code via SMS instead.
_FORCE_SMS_DEFAULT = (os.getenv("LOGIN_FORCE_SMS", "1").strip().lower() in ("1", "true", "yes", "on"))

def _friendly_error(e):
    name = type(e).__name__
    txt = str(e)
    low = txt.lower()
    if "flood" in low or "wait" in low:
        import re as _r
        m = _r.search(r"(\d+)", txt)
        secs = m.group(1) if m else "؟"
        return f"FloodWait: تلگرام محدودیت موقت گذاشته. لطفاً {secs} ثانیه صبر کن و دوباره تلاش کن."
    if "phone_number_invalid" in low or "phone number is invalid" in low:
        return "شماره نامعتبر است. با فرمت بین‌المللی بفرست (مثلاً +989123456789)."
    if "phone_number_banned" in low:
        return "این شماره توسط تلگرام مسدود شده است."
    if "phone_code_invalid" in low or "phone_code_expired" in low:
        return "کد تایید اشتباه یا منقضی شده است. دوباره درخواست کن."
    if "password_hash_invalid" in low:
        return "رمز دو مرحله‌ای اشتباه است."
    if "api_id" in low or "api hash" in low:
        return "مشکل در پیکربندی سرور (API_ID/API_HASH). با پشتیبانی تماس بگیر."
    return f"{name}: {txt}"


async def send_code(phone, force_sms=None):
    if force_sms is None:
        force_sms = _FORCE_SMS_DEFAULT
    if not API_ID or not API_HASH:
        return None, None, "خطای پیکربندی: API_ID یا API_HASH در تنظیمات سرور (Render) وجود ندارد."

    logging.info(f"[LOGIN] Attempting to send code to {phone} (force_sms={force_sms})")

    # Build a list of proxy candidates: TG_PROXY (if set) + pool links.
    candidates = []
    _tp = (os.getenv("TG_PROXY", "") or "").strip()
    if _tp:
        candidates.append(_tp)
    try:
        from selfbot.proxy_pool import load_proxies, mark_bad
        _pool = load_proxies()
        # Try up to 12 pool proxies to keep login fast.
        candidates.extend(_pool[:12])
    except Exception as _pe:
        logging.debug(f"[LOGIN] pool load failed: {_pe}")

    try:
        from selfbot.client import build_client as _build_client
    except Exception as _bce:
        logging.warning(f"[LOGIN] build_client import failed ({_bce}); falling back to manual client")
        _build_client = None

    last_err = None
    tried = 0
    for _cand in candidates:
        tried += 1
        client = None
        try:
            if _build_client is not None:
                client = _build_client(session_string="", forced_proxy_link=_cand)
            else:
                kwargs = _login_client_kwargs()
                client = TelegramClient(StringSession(), API_ID, API_HASH, **kwargs)
            await asyncio.wait_for(client.connect(), timeout=20.0)
            if not client.is_connected():
                raise RuntimeError("connect returned without an active connection")
            logging.info(f"[LOGIN] Connected to Telegram via candidate #{tried}.")
            break
        except Exception as _ce:
            last_err = _ce
            logging.warning(f"[LOGIN] candidate #{tried} failed: {type(_ce).__name__}: {str(_ce)[:120]}")
            try:
                from selfbot.proxy_pool import mark_bad as _mb
                _mb(_cand)
            except Exception:
                pass
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            client = None
            continue
    else:
        # no candidate worked
        logging.error(f"[LOGIN] all login proxy candidates failed ({tried} tried); last error: {last_err}")
        if last_err is not None:
            return None, None, _friendly_error(last_err)
        return None, None, "اتصال به تلگرام برقرار نشد. هیچ پروکسی سالمی پیدا نشد."

    try:
        try:
            sent_code = await asyncio.wait_for(
                client.send_code_request(phone, force_sms=bool(force_sms)), timeout=25.0
            )
            logging.info(f"[LOGIN] Code requested successfully (force_sms={force_sms}).")
        except Exception as _fse:
            _ename = type(_fse).__name__.lower()
            _emsg = str(_fse).lower()
            _sms_unavailable = (
                "sms" in _ename or "sms" in _emsg
                or "sendcodeunavailable" in _ename
                or "smscodecreationfailure" in _ename
            )
            if force_sms and _sms_unavailable and not isinstance(_fse, asyncio.TimeoutError):
                logging.warning(
                    f"[LOGIN] force_sms unsupported ({type(_fse).__name__}: {_fse}); retrying without force_sms"
                )
                sent_code = await asyncio.wait_for(
                    client.send_code_request(phone, force_sms=False), timeout=25.0
                )
                logging.info("[LOGIN] Code requested successfully (fallback force_sms=False).")
            else:
                raise
        return client, sent_code.phone_code_hash, None
    except asyncio.TimeoutError:
        logging.error("[LOGIN] send_code timeout (Telegram unreachable)")
        try:
            await client.disconnect()
        except Exception:
            pass
        return None, None, "Timeout: اتصال به تلگرام برقرار نشد."
    except Exception as e:
        logging.error(f"[LOGIN] send_code exception: {type(e).__name__}: {e}")
        try:
            await client.disconnect()
        except Exception:
            pass
        return None, None, _friendly_error(e)


async def _ensure_connected(client, timeout=20.0):
    try:
        if client is not None and client.is_connected():
            return True
    except Exception:
        pass
    try:
        await asyncio.wait_for(client.connect(), timeout=timeout)
        return client.is_connected()
    except Exception:
        return False


async def request_new_code(client, phone, force_sms=True, timeout=25.0):
    """Send a fresh login code on an existing (possibly disconnected) client."""
    try:
        if client is None:
            return None, "سشن یافت نشد. دوباره از «✨ ساخت سلف» شروع کن."
        try:
            if not client.is_connected():
                await asyncio.wait_for(client.connect(), timeout=20.0)
        except Exception:
            pass
        if not client.is_connected():
            return None, "اتصال به تلگرام برقرار نشد. دوباره تلاش کن."
        try:
            sent = await asyncio.wait_for(
                client.send_code_request(phone, force_sms=bool(force_sms)), timeout=timeout
            )
        except Exception as _fse:
            _ename = type(_fse).__name__.lower()
            _emsg = str(_fse).lower()
            _sms_unavailable = (
                "sms" in _ename or "sms" in _emsg
                or "sendcodeunavailable" in _ename
                or "smscodecreationfailure" in _ename
            )
            if force_sms and _sms_unavailable and not isinstance(_fse, asyncio.TimeoutError):
                logging.warning(
                    f"[LOGIN] resend force_sms unsupported ({type(_fse).__name__}: {_fse}); retrying without force_sms"
                )
                sent = await asyncio.wait_for(
                    client.send_code_request(phone, force_sms=False), timeout=timeout
                )
            else:
                raise
        return sent.phone_code_hash, None
    except asyncio.TimeoutError:
        return None, "Timeout: تلگرام پاسخ نداد. لطفاً دوباره تلاش کن یا TG_PROXY را تنظیم کن."
    except Exception as e:
        return None, _friendly_error(e)


async def verify_code(client, phone, code, phone_code_hash):
    try:
        await _ensure_connected(client)
        await client.sign_in(phone, code, phone_code_hash=phone_code_hash)
        return True, None
    except SessionPasswordNeededError:
        return False, '2FA_NEEDED'
    except Exception as e:
        return False, _friendly_error(e)


async def verify_password(client, password):
    try:
        await _ensure_connected(client)
        await client.sign_in(password=password)
        return True, None
    except Exception as e:
        return False, _friendly_error(e)
