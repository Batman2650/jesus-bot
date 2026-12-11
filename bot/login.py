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

# Read API credentials from environment (never hardcode secrets)
API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
if not API_ID or not API_HASH:
    raise RuntimeError("API_ID / API_HASH missing. Fill them in .env")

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


async def send_code(phone):
    client = None
    if not API_ID or not API_HASH:
        return None, None, "خطای پیکربندی: API_ID یا API_HASH در تنظیمات سرور (Render) وجود ندارد."
    try:
        logging.info(f"[LOGIN] Attempting to send code to {phone}")
        proxy = _get_proxy()
        kwargs = {"connection_retries": 5, "request_retries": 5, "timeout": 20}
        if proxy:
            kwargs["proxy"] = proxy
            logging.info(f"[LOGIN] Using proxy {proxy[0]}://{proxy[1]}:{proxy[2]}")
        else:
            logging.info("[LOGIN] No proxy configured (direct connection)")
        client = TelegramClient(StringSession(), API_ID, API_HASH, **kwargs)
        await asyncio.wait_for(client.connect(), timeout=25.0)
        if not client.is_connected():
            raise RuntimeError("connect returned without an active connection")
        logging.info(f"[LOGIN] Connected to Telegram.")
        sent_code = await asyncio.wait_for(client.send_code_request(phone), timeout=25.0)
        logging.info(f"[LOGIN] Code requested successfully.")
        return client, sent_code.phone_code_hash, None
    except asyncio.TimeoutError:
        logging.error("[LOGIN] send_code timeout (Telegram unreachable — set TG_PROXY on Render)")
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass
        return None, None, "Timeout: اتصال به تلگرام برقرار نشد. اگر سرور خارج از ایران نیست، مقدار TG_PROXY را تنظیم کنید."
    except Exception as e:
        logging.error(f"[LOGIN] send_code exception: {type(e).__name__}: {e}")
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass
        return None, None, _friendly_error(e)


async def verify_code(client, phone, code, phone_code_hash):
    try:
        await client.sign_in(phone, code, phone_code_hash=phone_code_hash)
        return True, None
    except SessionPasswordNeededError:
        return False, '2FA_NEEDED'
    except Exception as e:
        return False, _friendly_error(e)


async def verify_password(client, password):
    try:
        await client.sign_in(password=password)
        return True, None
    except Exception as e:
        return False, _friendly_error(e)
