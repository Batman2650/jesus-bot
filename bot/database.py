import asyncpg
import os
import asyncio
import time
from cryptography.fernet import Fernet

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Generate a key (in production, keep this in .env)
def _derive_stable_key() -> str:
    """Derive a stable Fernet key from an env-based secret so sessions survive restarts
    even when ENCRYPTION_KEY is not explicitly set.

    IMPORTANT: DATABASE_URL is INTENTIONALLY excluded from the seed chain.
    Previously, if a user migrated to a new Postgres without setting an
    explicit ENCRYPTION_KEY, the derived key changed silently and ALL sessions
    became undecryptable — looking like "session revoked" for every user.
    Seed only from env that never changes across DB migrations.
    """
    import hashlib, base64
    seed = (os.getenv("ENCRYPTION_KEY_SEED")
            or os.getenv("BOT_TOKEN")
            or os.getenv("SESSION_STRING")
            or "jesus-self-default")
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode()


ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY")
if not ENCRYPTION_KEY:
    ENCRYPTION_KEY = _derive_stable_key()
    print("[INFO] ENCRYPTION_KEY not set; using deterministic key derived from stable env secret (survives restarts).")
cipher_suite = Fernet(ENCRYPTION_KEY.encode())

DB_URL = os.getenv("DATABASE_URL")
if not DB_URL:
    raise RuntimeError("DATABASE_URL is not set in environment variables.")

# ── Fallback Postgres URL ──
# If the primary Neon project hits quota, the operator can set DB_FALLBACK_URL
# to another free Postgres (Neon 2nd project, Supabase, Railway, Render Postgres).
# No code change is required — the pool will try primary first, then fallback.
DB_FALLBACK_URL = (os.getenv("DB_FALLBACK_URL") or "").strip() or None
_active_db_url = {"url": DB_URL}  # current working URL

pool = None
_init_lock = asyncio.Lock()
_YAOOT_CACHE = {} # user_id -> (balance, timestamp)
_USER_CACHE = {}  # user_id -> (dict, timestamp)
_FLAGS_CACHE = {} # user_id -> (flags_dict, timestamp)
_OCEAN_ACTIVE_CACHE = {}
_OCEAN_ENABLED_CACHE = {}
_OCEAN_TARGET_CACHE = {}
_CACHE_TTL = 15.0  # seconds

def _invalidate_cache(user_id):
    _YAOOT_CACHE.pop(user_id, None)
    _USER_CACHE.pop(user_id, None)
    _FLAGS_CACHE.pop(user_id, None)
    _OCEAN_ACTIVE_CACHE.pop(user_id, None)
    _OCEAN_ENABLED_CACHE.pop(user_id, None)
    _OCEAN_TARGET_CACHE.pop(user_id, None)


async def _ensure_cfg(conn, user_id):
    """Make sure the user has a config row before an UPDATE."""
    await conn.execute(
        'INSERT INTO user_config (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING',
        user_id,
    )


async def _ensure_texts(conn, user_id):
    await conn.execute(
        'INSERT INTO user_texts (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING',
        user_id,
    )


async def _ensure_runtime(conn, user_id):
    await conn.execute(
        'INSERT INTO selfbot_runtime (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING',
        user_id,
    )

class DBQuotaExceeded(RuntimeError):
    """Raised when Neon reports the project quota/resources are exhausted.

    We DON'T sleep for 10 minutes inside init_db any more — that blocked
    startup before the web server could bind the port (Render port-scan
    timeout). Callers (start_all, manager_loop) catch this and retry later.
    """


async def init_db():
    global pool
    if pool is not None:
        return
    async with _init_lock:
        if pool is not None:
            return
        def _int_env(name, default):
            # A key present but EMPTY in .env (e.g. "DB_POOL_MIN=") must fall
            # back to the default instead of crashing the whole bot with
            # ValueError: invalid literal for int() with base 10: ''.
            _raw = (os.getenv(name) or "").strip()
            try:
                return int(_raw) if _raw else default
            except ValueError:
                print(f"[DB] ignoring non-numeric {name}={_raw!r}; using {default}")
                return default
        _pmin = _int_env("DB_POOL_MIN", 0)
        _pmax = _int_env("DB_POOL_MAX", 8)  # 2 wedged the shared pool; 8 keeps the bot responsive
        _candidates = [("primary", DB_URL)]
        if DB_FALLBACK_URL:
            _candidates.append(("fallback", DB_FALLBACK_URL))
        last_exc = None
        quota_seen = False
        for _name, _url in _candidates:
            try:
                pool = await asyncpg.create_pool(
                    _url,
                    min_size=_pmin,
                    max_size=_pmax,
                    statement_cache_size=0,
                    command_timeout=15,
                    max_inactive_connection_lifetime=120,
                    max_queries=2000,
                )
                try:
                    from bot.db_guard import install as _guard_install
                    _guard_install(pool)
                except Exception as _ge:
                    print(f"[DB-GUARD] install skipped: {_ge}")
                _active_db_url["url"] = _url
                if _name == "fallback":
                    print(f"[DB] Using FALLBACK database (primary unavailable)")
                break
            except Exception as e:
                last_exc = e
                _msg = str(e).lower()
                if "exceeded the quota" in _msg or "insufficientresources" in _msg or "quota" in _msg:
                    quota_seen = True
                    print(f"[DB] {_name} quota exhausted: {str(e)[:120]}")
                else:
                    print(f"[DB] {_name} connect failed: {type(e).__name__}: {str(e)[:120]}")
        if pool is None:
            if quota_seen:
                print("\n\n" + "=" * 60)
                print("🚨 خطای دیتابیس (Neon): سهمیه یا منابع پروژه شما در Neon تمام شده است!")
                print("داده‌های شما در دیتابیس سالم هستند. ربات هر ۱۰ دقیقه تلاش می‌کند تا دوباره وصل شود.")
                if DB_FALLBACK_URL:
                    print("⚠️ fallback هم ناموفق بود.")
                else:
                    print("💡 راه‌حل: DB_FALLBACK_URL را در Render ست کن.")
                print("=" * 60 + "\n\n")
                raise DBQuotaExceeded(str(last_exc))
            raise last_exc if last_exc else RuntimeError("DB connect failed")
        async with pool.acquire() as conn:
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    phone_number TEXT,
                    session_string TEXT,
                    is_active INTEGER DEFAULT 0,
                    yaqoot_balance INTEGER DEFAULT 0,
                    last_deduction TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                    session_invalid INTEGER DEFAULT 0,
                    session_invalid_reason TEXT,
                    is_banned INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # Column added for existing DBs that predate the ban feature.
            try:
                await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned INTEGER DEFAULT 0')
            except Exception:
                pass
            # Admin flag: users granted limited admin access (/charge, /users).
            try:
                await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin INTEGER DEFAULT 0')
            except Exception:
                pass
            # Persistent marker: user has built + logged in a selfbot at least once.
            # Never cleared on logout/ban, so /users can list real selfbot users.
            try:
                await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS logged_in_once INTEGER DEFAULT 0')
            except Exception:
                pass
            try:
                await conn.execute(
                    'UPDATE users SET logged_in_once = 1 '
                    'WHERE logged_in_once = 0 AND session_string IS NOT NULL'
                )
            except Exception:
                pass
            # App-level settings (e.g. SwapWallet API key set via /setkey).
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # Top-up orders (شارژ موجودی از طریق SwapWallet). One row per
            # user top-up request; the background poller matches the unique
            # pay_amount_usdt against confirmed SwapWallet deposits.
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS topup_orders (
                    order_id TEXT PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    yaqoot_amount INTEGER NOT NULL,
                    base_amount_usdt DOUBLE PRECISION NOT NULL,
                    pay_amount_usdt DOUBLE PRECISION NOT NULL,
                    network TEXT DEFAULT 'TRC20',
                    status TEXT DEFAULT 'pending',
                    tx_hash TEXT,
                    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMPTZ,
                    paid_at TIMESTAMPTZ
                )
            ''')
            try:
                await conn.execute(
                    'CREATE INDEX IF NOT EXISTS idx_topup_orders_user '
                    'ON topup_orders (user_id)'
                )
                await conn.execute(
                    'CREATE INDEX IF NOT EXISTS idx_topup_orders_status '
                    'ON topup_orders (status, expires_at)'
                )
            except Exception:
                pass
            # The old single wide `users` table is split by WRITE FREQUENCY.
            # Billing runs hourly and the selfbot heartbeat every minute; every
            # UPDATE rewrote the whole row, including the long text columns,
            # leaving dead TOAST tuples behind. That churn — not the settings
            # themselves — is what grew the database to hundreds of MB.
            #   users           -> identity + session + balance (small, hot)
            #   selfbot_runtime -> owner heartbeat + last-send timestamp (hottest)
            #   user_config     -> the settings the user actually chose (cold)
            #   user_texts      -> a few long free-text blobs (cold, biggest)
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS user_config (
                    user_id BIGINT PRIMARY KEY,
                    calc_on INTEGER DEFAULT 1,
                    trans_on INTEGER DEFAULT 1,
                    g_deleted INTEGER DEFAULT 1,
                    g_selfdestruct INTEGER DEFAULT 1,
                    g_edited INTEGER DEFAULT 1,
                    premium_trigger_on INTEGER DEFAULT 1,
                    meow_active INTEGER DEFAULT 0,
                    meow_interval TEXT,
                    meow_chat_id TEXT,
                    meow_chat_title TEXT,
                    fishing_active INTEGER DEFAULT 0,
                    fishing_interval TEXT,
                    fishing_next_ts DOUBLE PRECISION,
                    fish_mode_legendary TEXT,
                    fish_mode_epic TEXT,
                    fish_mode_rare TEXT,
                    fish_mode_common TEXT,
                    save_cat_active INTEGER DEFAULT 0,
                    save_cat_announce INTEGER DEFAULT 0,
                    save_cat_scanning INTEGER DEFAULT 0,
                    fridge_active INTEGER DEFAULT 0,
                    fridge_interval TEXT,
                    fridge_post_mode TEXT DEFAULT 'sell',
                    tabchi_active INTEGER DEFAULT 0,
                    tabchi_interval TEXT,
                    tabchi_target TEXT,
                    tabchi_target_title TEXT,
                    tabchi_banner_msg_id BIGINT,
                    tabchi_banner_msg_chat BIGINT,
                    tabchi_banner_kind TEXT,
                    tabchi_banner_name TEXT,
                    secretary_on INTEGER DEFAULT 0,
                    secretary_smart INTEGER DEFAULT 0,
                    lock_pv INTEGER DEFAULT 0,
                    always_online INTEGER DEFAULT 0,
                    always_typing INTEGER DEFAULT 0,
                    auto_seen INTEGER DEFAULT 0,
                    panel_chat_id BIGINT,
                    muted_users BIGINT[] DEFAULT '{}',
                    rotating_font_on INTEGER DEFAULT 0,
                    rotating_font_base TEXT,
                    clock_name_on INTEGER DEFAULT 0,
                    clock_name_base TEXT,
                    clock_style TEXT,
                    jesus_interact_on INTEGER DEFAULT 0,
                    jesus_interact_chat BIGINT,
                    jesus_interact_mode TEXT,
                    jesus_interact_target BIGINT,
                    jesus_interact_target_name TEXT,
                    jesus_interact_directive TEXT,
                    jesus_interact_family INTEGER DEFAULT 0,
                    jesus_interact_expires DOUBLE PRECISION,
                    jesus_interact_ttl DOUBLE PRECISION
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS user_texts (
                    user_id BIGINT PRIMARY KEY,
                    tabchi_text TEXT,
                    tabchi_banner_text TEXT,
                    tabchi_targets TEXT,
                    secretary_text TEXT,
                    secretary_persona TEXT,
                    jesus_persona TEXT
                )
            ''')
            await conn.execute('ALTER TABLE user_texts ADD COLUMN IF NOT EXISTS jesus_persona TEXT')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS selfbot_runtime (
                    user_id BIGINT PRIMARY KEY,
                    owner TEXT,
                    owner_ts TIMESTAMPTZ,
                    tabchi_last_send DOUBLE PRECISION
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS mandatory_channels (
                    chat_id BIGINT PRIMARY KEY,
                    title TEXT,
                    link TEXT,
                    added_by BIGINT,
                    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # ── One-time migration off the old wide `users` rows ──
            try:
                _old_cols = {r['column_name'] for r in await conn.fetch(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'users'"
                )}
                _cfg_cols = [
                    'calc_on', 'trans_on', 'g_deleted', 'g_selfdestruct', 'g_edited',
                    'premium_trigger_on', 'meow_active', 'meow_interval',
                    'meow_chat_id', 'meow_chat_title', 'fishing_active',
                    'fishing_interval', 'fish_mode_legendary', 'fish_mode_epic',
                    'fish_mode_rare', 'fish_mode_common', 'save_cat_active',
                    'save_cat_announce', 'save_cat_scanning', 'fridge_active',
                    'fridge_interval', 'fridge_post_mode', 'tabchi_active',
                    'tabchi_interval', 'tabchi_target', 'tabchi_target_title',
                    'tabchi_banner_msg_id', 'tabchi_banner_msg_chat',
                    'tabchi_banner_kind', 'tabchi_banner_name', 'secretary_on',
                    'secretary_smart', 'lock_pv', 'always_online', 'always_typing',
                    'auto_seen', 'panel_chat_id', 'muted_users',
                    'rotating_font_on', 'rotating_font_base',
                    'clock_name_on', 'clock_name_base',
                ]
                _have = [c for c in _cfg_cols if c in _old_cols]
                if _have:
                    _c = ', '.join(_have)
                    await conn.execute(
                        f"INSERT INTO user_config (user_id, {_c}) "
                        f"SELECT user_id, {_c} FROM users "
                        f"ON CONFLICT (user_id) DO NOTHING"
                    )
                _txt_cols = ['tabchi_text', 'tabchi_banner_text', 'tabchi_targets',
                             'secretary_text', 'secretary_persona']
                _have_t = [c for c in _txt_cols if c in _old_cols]
                if _have_t:
                    _c = ', '.join(_have_t)
                    await conn.execute(
                        f"INSERT INTO user_texts (user_id, {_c}) "
                        f"SELECT user_id, {_c} FROM users "
                        f"ON CONFLICT (user_id) DO NOTHING"
                    )
                if 'tabchi_last_send' in _old_cols:
                    await conn.execute(
                        "INSERT INTO selfbot_runtime (user_id, tabchi_last_send) "
                        "SELECT user_id, tabchi_last_send FROM users "
                        "WHERE tabchi_last_send IS NOT NULL "
                        "ON CONFLICT (user_id) DO NOTHING"
                    )
                _drop_cols = [
                    'tabchi_text', 'tabchi_banner_text', 'tabchi_targets',
                    'secretary_text', 'secretary_persona', 'tabchi_last_send',
                    'ocean_active', 'ocean_enabled',
                    'ocean_target_chat_id', 'ocean_target_chat_title',
                    'panel_thumb_template', 'panel_thumb_circle',
                    'tabchi_banner_b64',
                ] + _cfg_cols
                for _col in _drop_cols:
                    if _col in _old_cols:
                        try:
                            await conn.execute(f'ALTER TABLE users DROP COLUMN IF EXISTS {_col}')
                        except Exception:
                            pass
            except Exception as _me:
                print(f"[DB] slim-schema migration skipped: {type(_me).__name__}: {_me}")
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS global_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            ''')
            # ── DB memory cleanup: thumbnail/live-template storage is no longer used ──
            try:
                await conn.execute(
                    "DELETE FROM global_settings WHERE key IN "
                    "('panel_template_b64', 'panel_template_circle', 'live_template')"
                )
            except Exception:
                pass
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS enemies (
                    user_id BIGINT NOT NULL,
                    enemy_id BIGINT NOT NULL,
                    enemy_name TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, enemy_id)
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS curses (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS jesus_notes (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # Per-person, per-owner short-term conversation memory (1 hour).
            # Isolated by (owner_id, sender_id) so every user's chat with Jesus
            # stays private even when several self-bot accounts share a group.
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS jesus_chat_memory (
                    id SERIAL PRIMARY KEY,
                    owner_id BIGINT NOT NULL,
                    sender_id BIGINT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            try:
                await conn.execute(
                    'CREATE INDEX IF NOT EXISTS idx_jesus_chat_memory_owner_sender '
                    'ON jesus_chat_memory (owner_id, sender_id, id)'
                )
            except Exception:
                pass
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS premium_emoji_map (
                    user_id BIGINT NOT NULL,
                    trigger TEXT NOT NULL,
                    document_id BIGINT NOT NULL,
                    emoji TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, trigger)
                )
            ''')

async def add_user(user_id, username, first_name):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, username, first_name) VALUES ($1, $2, $3)
            ON CONFLICT (user_id) DO UPDATE SET username = $2, first_name = $3
        ''', user_id, username, first_name)
    _invalidate_cache(user_id)


async def get_anti_rip_enabled(user_id):
    """Per-user Anti-Rip toggle. Default ON (1) for all users."""
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE user_config ADD COLUMN IF NOT EXISTS anti_rip_enabled INTEGER DEFAULT 1')
            row = await conn.fetchrow('SELECT anti_rip_enabled FROM user_config WHERE user_id = $1', int(user_id))
            if row is None:
                return True
            return bool(row['anti_rip_enabled'] if row['anti_rip_enabled'] is not None else 1)
        except Exception:
            return True


async def set_anti_rip_enabled(user_id, enabled: bool):
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE user_config ADD COLUMN IF NOT EXISTS anti_rip_enabled INTEGER DEFAULT 1')
        except Exception:
            pass
        await conn.execute(
            'INSERT INTO user_config (user_id, anti_rip_enabled) VALUES ($1, $2) '
            'ON CONFLICT (user_id) DO UPDATE SET anti_rip_enabled = $2',
            int(user_id), 1 if enabled else 0,
        )
    _invalidate_cache(user_id)


async def set_quiet_until(user_id, until_ts):
    """Persist Anti-Rip Silent Mode deadline (epoch seconds; 0 = off)."""
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE selfbot_runtime ADD COLUMN IF NOT EXISTS quiet_until DOUBLE PRECISION DEFAULT 0')
        except Exception:
            pass
        await conn.execute(
            'INSERT INTO selfbot_runtime (user_id, quiet_until) VALUES ($1, $2) '
            'ON CONFLICT (user_id) DO UPDATE SET quiet_until = $2',
            int(user_id), float(until_ts or 0),
        )
    _invalidate_cache(user_id)


async def get_quiet_until(user_id):
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE selfbot_runtime ADD COLUMN IF NOT EXISTS quiet_until DOUBLE PRECISION DEFAULT 0')
            row = await conn.fetchrow('SELECT quiet_until FROM selfbot_runtime WHERE user_id = $1', int(user_id))
            return float(row['quiet_until'] or 0) if row else 0.0
        except Exception:
            return 0.0


async def get_all_quiet_users():
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE selfbot_runtime ADD COLUMN IF NOT EXISTS quiet_until DOUBLE PRECISION DEFAULT 0')
            return await conn.fetch(
                'SELECT user_id, quiet_until FROM selfbot_runtime WHERE quiet_until > 0'
            )
        except Exception:
            return []


async def ban_user(user_id, reason=None):
    """Ban a user from selfbot: mark banned + deactivate + wipe the session
    so they can't be restarted, and flag them so the login flow refuses them."""
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned INTEGER DEFAULT 0')
        except Exception:
            pass
        await conn.execute(
            'UPDATE users SET is_banned = 1, is_active = 0, session_string = NULL, '
            'session_invalid = 1, session_invalid_reason = $2 WHERE user_id = $1',
            user_id, (str(reason)[:300] if reason else 'banned_by_admin'),
        )
    _invalidate_cache(user_id)


async def unban_user(user_id):
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned INTEGER DEFAULT 0')
        except Exception:
            pass
        await conn.execute(
            'UPDATE users SET is_banned = 0, session_invalid = 0, '
            'session_invalid_reason = NULL WHERE user_id = $1',
            user_id,
        )
    _invalidate_cache(user_id)


async def is_user_banned(user_id):
    await init_db()
    async with pool.acquire() as conn:
        try:
            row = await conn.fetchrow('SELECT is_banned FROM users WHERE user_id = $1', user_id)
            return bool(row and row['is_banned'])
        except Exception:
            return False


async def set_user_admin(user_id, is_admin: bool = True):
    """Grant/revoke limited admin rights (only /charge and /users)."""
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin INTEGER DEFAULT 0')
        except Exception:
            pass
        await conn.execute(
            'UPDATE users SET is_admin = $2 WHERE user_id = $1',
            int(user_id), 1 if is_admin else 0,
        )
    _invalidate_cache(user_id)


async def is_user_admin(user_id):
    await init_db()
    async with pool.acquire() as conn:
        try:
            row = await conn.fetchrow('SELECT is_admin FROM users WHERE user_id = $1', user_id)
            return bool(row and row['is_admin'])
        except Exception:
            return False


async def get_all_user_ids():
    """Return user_id list of every registered user (for /خیرات broadcast)."""
    await init_db()
    async with pool.acquire() as conn:
        rows = await conn.fetch('SELECT user_id FROM users')
        return [int(r['user_id']) for r in rows]


async def get_all_users(only_logged_in=False):
    """Return registered users.

    When `only_logged_in` is True, only users who have logged in / built a
    selfbot at least once are returned (even if currently logged out or
    inactive). Those who only pressed /start are excluded.
    """
    await init_db()
    async with pool.acquire() as conn:
        _where = ' WHERE logged_in_once = 1' if only_logged_in else ''
        try:
            return await conn.fetch(
                'SELECT user_id, username, first_name, phone_number, is_active, '
                'is_banned, is_admin, yaqoot_balance, created_at FROM users'
                + _where + ' ORDER BY created_at DESC'
            )
        except Exception:
            # is_banned / logged_in_once columns missing on very first boot
            try:
                return await conn.fetch(
                    'SELECT user_id, username, first_name, phone_number, is_active, '
                    'yaqoot_balance, created_at FROM users'
                    + _where + ' ORDER BY created_at DESC'
                )
            except Exception:
                return await conn.fetch(
                    'SELECT user_id, username, first_name, phone_number, is_active, '
                    'yaqoot_balance, created_at FROM users ORDER BY created_at DESC'
                )

async def get_user(user_id):
    import time
    now = time.time()
    cached = _USER_CACHE.get(user_id)
    if cached and (now - cached[1]) < _CACHE_TTL:
        return cached[0]
    await init_db()
    async with pool.acquire() as conn:
        u = await conn.fetchrow('SELECT * FROM users WHERE user_id = $1', user_id)
        if not u:
            return None
        merged = dict(u)
        for _tbl in ('user_config', 'user_texts', 'selfbot_runtime'):
            try:
                _r = await conn.fetchrow(f'SELECT * FROM {_tbl} WHERE user_id = $1', user_id)
                if _r:
                    merged.update(dict(_r))
            except Exception:
                pass
        _USER_CACHE[user_id] = (merged, now)
        return merged

_DECRYPT_WARNED = set()

async def get_decrypted_session(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT session_string FROM users WHERE user_id = $1', user_id)
        if row and row['session_string']:
            try:
                return cipher_suite.decrypt(row['session_string'].encode()).decode()
            except Exception as dec_exc:
                # Almost always: ENCRYPTION_KEY on this host differs from the one
                # used when the session was saved. NEVER wipe the stored session:
                # it is unrecoverable if we delete it. Just skip starting the
                # client and log once, so fixing ENCRYPTION_KEY restores everyone.
                if user_id not in _DECRYPT_WARNED:
                    _DECRYPT_WARNED.add(user_id)
                    print(
                        f"[DB] session decrypt failed for {user_id} "
                        f"({type(dec_exc).__name__}) — check ENCRYPTION_KEY matches the "
                        f"host that saved it; keeping session intact"
                    )
                return None
        return None

async def set_user_phone(user_id, phone):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET phone_number = $1 WHERE user_id = $2', phone, user_id)
    _invalidate_cache(user_id)


async def mark_session_invalid(user_id, reason):
    """Flag a user's session as unusable. Stops manager_loop from retrying
    forever and shows a clear re-login prompt in the panel."""
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS session_invalid INTEGER DEFAULT 0')
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS session_invalid_reason TEXT')
        await conn.execute(
            'UPDATE users SET session_invalid = 1, session_invalid_reason = $1 WHERE user_id = $2',
            str(reason)[:300], user_id,
        )
    _invalidate_cache(user_id)


async def clear_session_invalid(user_id):
    """Clear the invalid-session flag (called after a successful re-login)."""
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS session_invalid INTEGER DEFAULT 0')
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS session_invalid_reason TEXT')
        await conn.execute(
            'UPDATE users SET session_invalid = 0, session_invalid_reason = NULL WHERE user_id = $1',
            user_id,
        )
    _invalidate_cache(user_id)


async def is_session_invalid(user_id):
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS session_invalid INTEGER DEFAULT 0')
            row = await conn.fetchrow('SELECT session_invalid FROM users WHERE user_id = $1', user_id)
            return bool(row and row['session_invalid'])
        except Exception:
            return False

async def get_yaqoot(user_id):
    import time
    now = time.time()
    cached = _YAOOT_CACHE.get(user_id)
    if cached and (now - cached[1]) < _CACHE_TTL:
        return cached[0]
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT yaqoot_balance FROM users WHERE user_id = $1', user_id)
        val = row['yaqoot_balance'] if row else 0
        _YAOOT_CACHE[user_id] = (val, now)
        return val

async def add_yaqoot(user_id, amount):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, yaqoot_balance) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET yaqoot_balance = COALESCE(users.yaqoot_balance, 0) + $2
        ''', user_id, amount)


async def set_yaqoot(user_id, amount):
    """Set a user's yaqoot balance to an exact value (admin /sik)."""
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, yaqoot_balance) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET yaqoot_balance = $2
        ''', int(user_id), int(amount))


# ── Top-up orders (شارژ موجودی از طریق SwapWallet) ──────────────────────

async def create_topup_order(order_id, user_id, yaqoot_amount, base_amount_usdt,
                             pay_amount_usdt, network, ttl_minutes=10,
                             message_id=None, chat_id=None):
    """Insert a pending top-up order. Returns the created row."""
    await init_db()
    import datetime as _dt
    expires = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(minutes=int(ttl_minutes))
    async with pool.acquire() as conn:
        try:
            await conn.execute('ALTER TABLE topup_orders ADD COLUMN IF NOT EXISTS message_id BIGINT')
            await conn.execute('ALTER TABLE topup_orders ADD COLUMN IF NOT EXISTS chat_id BIGINT')
        except Exception:
            pass
        await conn.execute(
            '''INSERT INTO topup_orders
               (order_id, user_id, yaqoot_amount, base_amount_usdt, pay_amount_usdt,
                network, status, expires_at, message_id, chat_id)
               VALUES ($1, $2, $3, $4, $5, $6, 'pending', $7, $8, $9)
               ON CONFLICT (order_id) DO NOTHING''',
            order_id, int(user_id), int(yaqoot_amount),
            float(base_amount_usdt), float(pay_amount_usdt), network, expires,
            int(message_id) if message_id else None,
            int(chat_id) if chat_id else None,
        )
        return await conn.fetchrow('SELECT * FROM topup_orders WHERE order_id = $1', order_id)


async def get_pending_topups():
    """Return all pending, non-expired top-up orders (oldest first).

    Used by the SwapWallet poller to match incoming deposits.
    """
    await init_db()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM topup_orders WHERE status = 'pending' ORDER BY created_at ASC"
        )
    out = []
    for r in rows:
        d = dict(r)
        created = d.get("created_at")
        try:
            d["created_ts"] = created.timestamp() if created else 0
        except Exception:
            d["created_ts"] = 0
        out.append(d)
    return out


async def mark_topup_paid(order_id, tx_hash=""):
    """Atomically mark a pending order as paid.

    Returns True only if THIS call performed the transition (prevents
    double-crediting when the poller sees the same deposit twice).
    """
    await init_db()
    async with pool.acquire() as conn:
        res = await conn.execute(
            '''UPDATE topup_orders
               SET status = 'paid', tx_hash = $2, paid_at = CURRENT_TIMESTAMP
               WHERE order_id = $1 AND status = 'pending' ''',
            order_id, tx_hash or "",
        )
    try:
        return str(res).strip().upper().endswith(" 1")
    except Exception:
        return False


async def expire_old_topups():
    """Mark expired pending orders, return them (for UI notice), and drop
    abandoned ones after 24h."""
    await init_db()
    expired_rows = []
    async with pool.acquire() as conn:
        try:
            rows = await conn.fetch(
                "SELECT * FROM topup_orders WHERE status = 'pending' "
                "AND expires_at < CURRENT_TIMESTAMP"
            )
            expired_rows = [dict(r) for r in rows]
            await conn.execute(
                "UPDATE topup_orders SET status = 'expired' "
                "WHERE status = 'pending' AND expires_at < CURRENT_TIMESTAMP"
            )
        except Exception:
            pass
        try:
            await conn.execute(
                "DELETE FROM topup_orders WHERE status IN ('expired','failed') "
                "AND created_at < CURRENT_TIMESTAMP - INTERVAL '24 hours'"
            )
        except Exception:
            pass
    return expired_rows


async def get_user_topups(user_id, limit=10):
    """Return the user's recent top-up orders (newest first)."""
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT * FROM topup_orders WHERE user_id = $1 "
            "ORDER BY created_at DESC LIMIT $2",
            int(user_id), int(limit),
        )


async def set_setting(key, value):
    """Upsert an app-level setting (e.g. SwapWallet API key)."""
    await init_db()
    async with pool.acquire() as conn:
        # Ensure the table exists even if this process started before the
        # table was introduced (init_db returns early once pool is ready).
        try:
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
                )
            ''')
        except Exception:
            pass
        await conn.execute(
            '''INSERT INTO app_settings (key, value) VALUES ($1, $2)
               ON CONFLICT (key) DO UPDATE SET value = $2, updated_at = CURRENT_TIMESTAMP''',
            str(key), str(value),
        )


async def get_setting(key, default=None):
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
                )
            ''')
        except Exception:
            pass
        row = await conn.fetchrow('SELECT value FROM app_settings WHERE key = $1', str(key))
    return row['value'] if row else default


async def get_active_topup(user_id):
    """Return the user's most recent pending, non-expired order (or None)."""
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM topup_orders WHERE user_id = $1 AND status = 'pending' "
            "AND expires_at >= CURRENT_TIMESTAMP ORDER BY created_at DESC LIMIT 1",
            int(user_id),
        )
    return dict(row) if row else None

async def save_session(user_id, session_string):
    await init_db()
    async with pool.acquire() as conn:
        # Refuse to store a session for a banned user.
        try:
            _b = await conn.fetchval('SELECT is_banned FROM users WHERE user_id = $1', user_id)
            if _b:
                raise PermissionError(f"user {user_id} is banned")
        except PermissionError:
            raise
        except Exception:
            pass
    encrypted_session = cipher_suite.encrypt(session_string.encode()).decode()
    async with pool.acquire() as conn:
        # UPSERT: create row if it doesn't exist (common after 2FA login)
        await conn.execute('''
            INSERT INTO users (user_id, session_string, is_active, logged_in_once, last_deduction)
            VALUES ($1, $2, 1, 1, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id) DO UPDATE
            SET session_string = EXCLUDED.session_string,
                is_active = 1,
                logged_in_once = 1,
                last_deduction = COALESCE(users.last_deduction, CURRENT_TIMESTAMP)
        ''', user_id, encrypted_session)
    # CRITICAL: bust the 15s user cache so the panel immediately sees the new
    # session + is_active=1 instead of the stale pre-login row.
    _invalidate_cache(user_id)

async def set_user_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        # Never allow a banned user to be activated.
        if is_active:
            try:
                _b = await conn.fetchval('SELECT is_banned FROM users WHERE user_id = $1', user_id)
                if _b:
                    return False
            except Exception:
                pass
        await conn.execute('UPDATE users SET is_active = $1 WHERE user_id = $2', is_active, user_id)
    _invalidate_cache(user_id)
    return True

async def set_meow_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET meow_active = $1 WHERE user_id = $2', int(bool(is_active)), user_id)

async def get_meow_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT meow_active FROM user_config WHERE user_id = $1', user_id)
        return bool(row['meow_active']) if row and row['meow_active'] else False

async def get_all_meow_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT user_id, meow_chat_id, meow_chat_title FROM user_config WHERE meow_active = 1')

async def set_meow_interval(user_id, interval_str):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET meow_interval = $1 WHERE user_id = $2', interval_str, user_id)

async def set_fishing_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET fishing_active = $1 WHERE user_id = $2', int(bool(is_active)), user_id)

async def get_fishing_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT fishing_active FROM user_config WHERE user_id = $1', user_id)
        return bool(row['fishing_active']) if row and row['fishing_active'] else False

FISH_RARITIES = ("legendary", "epic", "rare", "common")
FISH_MODES = ("sell", "cat", "fridge")

async def set_fish_mode(user_id, rarity, mode):
    await init_db()
    if rarity not in FISH_RARITIES:
        return
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute(f"UPDATE user_config SET fish_mode_{rarity} = $1 WHERE user_id = $2", mode, user_id)

async def get_fish_modes(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT fish_mode_legendary, fish_mode_epic, fish_mode_rare, fish_mode_common FROM user_config WHERE user_id = $1", user_id)
        out = {}
        for r in FISH_RARITIES:
            v = row['fish_mode_' + r] if row else None
            out[r] = v or "sell"
        return out


async def get_all_fishing_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT user_id, meow_chat_id, meow_chat_title FROM user_config WHERE fishing_active = 1')

async def set_fishing_interval(user_id, interval_str):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET fishing_interval = $1 WHERE user_id = $2', interval_str, user_id)

async def get_fishing_interval(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT fishing_interval FROM user_config WHERE user_id = $1', user_id)
        return row['fishing_interval'] if row and row['fishing_interval'] else None


async def set_fishing_next_ts(user_id, ts):
    """Persist the next scheduled fishing send (wall-clock epoch seconds)."""
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        try:
            await conn.execute(
                'UPDATE user_config SET fishing_next_ts = $1 WHERE user_id = $2',
                float(ts), user_id,
            )
        except Exception:
            try:
                await conn.execute(
                    'ALTER TABLE user_config ADD COLUMN IF NOT EXISTS fishing_next_ts DOUBLE PRECISION'
                )
                await conn.execute(
                    'UPDATE user_config SET fishing_next_ts = $1 WHERE user_id = $2',
                    float(ts), user_id,
                )
            except Exception:
                pass


async def get_fishing_next_ts(user_id):
    """Return the persisted next scheduled fishing send (0.0 if unknown)."""
    await init_db()
    async with pool.acquire() as conn:
        try:
            row = await conn.fetchrow(
                'SELECT fishing_next_ts FROM user_config WHERE user_id = $1', user_id
            )
            return float(row['fishing_next_ts']) if row and row['fishing_next_ts'] else 0.0
        except Exception:
            return 0.0


# ── Fridge (یخچال) auto-pilot settings ──────────────────────────
async def set_fridge_interval(user_id, interval_str):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET fridge_interval = $1 WHERE user_id = $2', interval_str, user_id)


async def get_fridge_interval(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT fridge_interval FROM user_config WHERE user_id = $1', user_id)
        return row['fridge_interval'] if row and row['fridge_interval'] else None


async def set_fridge_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET fridge_active = $1 WHERE user_id = $2', int(bool(is_active)), user_id)


async def get_fridge_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT fridge_active FROM user_config WHERE user_id = $1', user_id)
        return bool(row['fridge_active']) if row and row['fridge_active'] else False


async def get_all_fridge_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT user_id, meow_chat_id, meow_chat_title FROM user_config WHERE fridge_active = 1')


# ── Tabchi persistent schedule (survives selfbot restart) ─────────
async def set_tabchi_last_send(user_id, ts):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_runtime(conn, user_id)
        await conn.execute('UPDATE selfbot_runtime SET tabchi_last_send = $1 WHERE user_id = $2', float(ts), user_id)


async def get_tabchi_last_send(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT tabchi_last_send FROM selfbot_runtime WHERE user_id = $1', user_id)
        return float(row['tabchi_last_send']) if row and row['tabchi_last_send'] else 0.0


# Action to take on a fish AFTER it has been cooked (sell it or feed it to the cat).
FRIDGE_POST_MODES = ("sell", "cat")


async def set_fridge_post_mode(user_id, mode):
    await init_db()
    if mode not in FRIDGE_POST_MODES:
        mode = "sell"
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute("UPDATE user_config SET fridge_post_mode = $1 WHERE user_id = $2", mode, user_id)


async def get_fridge_post_mode(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT fridge_post_mode FROM user_config WHERE user_id = $1", user_id)
        val = row['fridge_post_mode'] if row and row['fridge_post_mode'] else 'sell'
        return val if val in FRIDGE_POST_MODES else 'sell'

# ── Ocean auto-player settings ────────────────────────────────────
# REMOVED: the ocean feature was deleted from the schema (its columns are
# dropped in init_db). These no-op stubs stay so older callers (panel button,
# selfbot plugin) don't raise AttributeError at import time.
async def set_ocean_active(user_id, is_active):
    return None

async def get_ocean_active(user_id):
    return False

async def set_ocean_enabled(user_id, tasks_list):
    return None

async def get_ocean_enabled(user_id):
    return []

async def set_ocean_target(user_id, chat_id, chat_title):
    return None

async def get_ocean_target(user_id):
    return None

async def get_all_ocean_active_users():
    return []


async def set_save_cat_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute("UPDATE user_config SET save_cat_active = $1 WHERE user_id = $2", int(bool(is_active)), user_id)

async def get_save_cat_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT save_cat_active FROM user_config WHERE user_id = $1", user_id)
        return bool(row['save_cat_active']) if row and row['save_cat_active'] else False

async def set_save_cat_scanning(user_id, on):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute("UPDATE user_config SET save_cat_scanning = $1 WHERE user_id = $2", int(bool(on)), user_id)

async def get_save_cat_scanning(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT save_cat_scanning FROM user_config WHERE user_id = $1", user_id)
        return bool(row['save_cat_scanning']) if row and row['save_cat_scanning'] else False

async def set_save_cat_announce(user_id, on):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute("UPDATE user_config SET save_cat_announce = $1 WHERE user_id = $2", int(bool(on)), user_id)

async def get_save_cat_announce(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT save_cat_announce FROM user_config WHERE user_id = $1", user_id)
        return bool(row['save_cat_announce']) if row and row['save_cat_announce'] else False

async def get_all_save_cat_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch("SELECT user_id FROM user_config WHERE save_cat_active = 1")


# ── Save-cat rescue watch (very compact: one row per user+chat) ─────
async def ensure_save_cat_watch_table():
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS save_cat_watch (
                user_id BIGINT NOT NULL,
                chat_id BIGINT NOT NULL,
                next_ts DOUBLE PRECISION NOT NULL,
                PRIMARY KEY (user_id, chat_id)
            )
        ''')


async def seed_save_cat_watch(user_id, chat_ids, next_ts):
    await ensure_save_cat_watch_table()
    if not chat_ids:
        return
    async with pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO save_cat_watch (user_id, chat_id, next_ts) "
            "VALUES ($1, $2, $3) ON CONFLICT (user_id, chat_id) DO NOTHING",
            [(int(user_id), int(cid), float(next_ts)) for cid in chat_ids],
        )


async def get_due_save_cat_watch(user_id, now_ts, lead=60.0, limit=10):
    await ensure_save_cat_watch_table()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT chat_id, next_ts FROM save_cat_watch "
            "WHERE user_id = $1 AND next_ts <= $2 "
            "ORDER BY next_ts LIMIT $3",
            int(user_id), float(now_ts) + float(lead), int(limit),
        )


async def set_save_cat_watch_next(user_id, chat_id, next_ts):
    await ensure_save_cat_watch_table()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO save_cat_watch (user_id, chat_id, next_ts) "
            "VALUES ($1, $2, $3) "
            "ON CONFLICT (user_id, chat_id) DO UPDATE SET next_ts = EXCLUDED.next_ts",
            int(user_id), int(chat_id), float(next_ts),
        )


async def touch_save_cat_watch(user_id, chat_id, rescue_ts, interval=1500.0):
    """Record the last rescue-message time; next scan = rescue_ts + interval."""
    await ensure_save_cat_watch_table()
    next_ts = float(rescue_ts) + float(interval)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO save_cat_watch (user_id, chat_id, next_ts) "
            "VALUES ($1, $2, $3) "
            "ON CONFLICT (user_id, chat_id) DO UPDATE SET "
            "next_ts = GREATEST(save_cat_watch.next_ts, EXCLUDED.next_ts)",
            int(user_id), int(chat_id), next_ts,
        )

async def get_meow_interval(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT meow_interval FROM user_config WHERE user_id = $1', user_id)
        return row['meow_interval'] if row and row['meow_interval'] else None

async def set_meow_target_db(user_id, chat_id, chat_title):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute(
            'UPDATE user_config SET meow_chat_id = $1, meow_chat_title = $2 WHERE user_id = $3',
            chat_id, chat_title, user_id,
        )

async def get_meow_target_db(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT meow_chat_id, meow_chat_title FROM user_config WHERE user_id = $1', user_id)
        if row and row['meow_chat_id']:
            return {"chat_id": row['meow_chat_id'], "chat_title": row['meow_chat_title']}
        return None

async def get_feature_flags(user_id):
    import time
    now = time.time()
    cached = _FLAGS_CACHE.get(user_id)
    if cached and (now - cached[1]) < _CACHE_TTL:
        return cached[0]
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT calc_on, trans_on, g_deleted, g_selfdestruct, g_edited FROM user_config WHERE user_id = $1",
            user_id,
        )
        if not row:
            res = {"calc_on": True, "trans_on": True, "g_deleted": True, "g_selfdestruct": True, "g_edited": True}
        else:
            res = {
                "calc_on": bool(row["calc_on"]),
                "trans_on": bool(row["trans_on"]),
                "g_deleted": bool(row["g_deleted"]),
                "g_selfdestruct": bool(row["g_selfdestruct"]),
                "g_edited": bool(row["g_edited"]),
            }
        _FLAGS_CACHE[user_id] = (res, now)
        return res


async def toggle_feature(user_id, column, default=1):
    """Flip a boolean feature column for a user. Returns new value."""
    _invalidate_cache(user_id)
    await init_db()
    allowed = {"calc_on", "trans_on", "g_deleted", "g_selfdestruct", "g_edited"}
    if column not in allowed:
        raise ValueError("bad column")
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        row = await conn.fetchrow(f"SELECT {column} FROM user_config WHERE user_id = $1", user_id)
        cur = row[column] if row else default
        new = 0 if cur else 1
        await conn.execute(f"UPDATE user_config SET {column} = $1 WHERE user_id = $2", new, user_id)
        return bool(new)


async def set_feature(user_id, column, value: bool):
    await init_db()
    allowed = {"calc_on", "trans_on", "g_deleted", "g_selfdestruct", "g_edited"}
    if column not in allowed:
        raise ValueError("bad column")
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute(f"UPDATE user_config SET {column} = $1 WHERE user_id = $2", 1 if value else 0, user_id)


async def get_all_active_users():
    await init_db()
    async with pool.acquire() as conn:
        try:
            return await conn.fetch(
                'SELECT * FROM users WHERE is_active = 1 AND COALESCE(is_banned, 0) = 0'
            )
        except Exception:
            return await conn.fetch('SELECT * FROM users WHERE is_active = 1')


async def get_db_size_report():
    """Return a short report of current DB usage (bytes per table + total)."""
    await init_db()
    async with pool.acquire() as conn:
        # Total DB size
        total_row = await conn.fetchrow("SELECT pg_database_size(current_database()) AS b")
        total_bytes = int(total_row['b']) if total_row else 0
        # Per-table size (top 10)
        rows = await conn.fetch('''
            SELECT relname AS table_name,
                   pg_total_relation_size(C.oid) AS bytes
            FROM pg_class C
            LEFT JOIN pg_namespace N ON (N.oid = C.relnamespace)
            WHERE nspname NOT IN ('pg_catalog', 'information_schema')
              AND C.relkind IN ('r','p')
            ORDER BY bytes DESC
            LIMIT 10
        ''')
        tables = [{'name': r['table_name'], 'bytes': int(r['bytes'])} for r in rows]
        # Row counts for the biggest logical tables
        counts = {}
        for t in ('users', 'premium_emoji_map', 'enemies', 'curses', 'secure_msgs', 'premium_resend'):
            try:
                c = await conn.fetchval(f"SELECT COUNT(*) FROM {t}")
                counts[t] = int(c or 0)
            except Exception:
                counts[t] = None
    return {'total_bytes': total_bytes, 'tables': tables, 'counts': counts}


def _fmt_bytes(b):
    try:
        b = float(b)
    except Exception:
        return str(b)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"


# ── Premium emoji triggers (selfbot inline premium emoji) ──
async def store_premium_send(user_id, text, entities):
    """Store a pending premium-emoji resend for the bot inline trick.

    Non-premium accounts cannot attach MessageEntityCustomEmoji to their
    own outgoing messages — Telegram downgrades them to plain emoji. Bots,
    however, CAN send custom-emoji entities via inline results (via_bot).
    So the selfbot stores {text, entities} here, then queries the inline
    bot with a short token; the bot fetches it and returns an inline result
    whose input_message_content carries the custom-emoji entities.
    """
    import json as _json, secrets as _secrets
    await init_db()
    token = _secrets.token_urlsafe(16)
    payload = _json.dumps({"t": text, "e": entities}, ensure_ascii=False)
    async with pool.acquire() as conn:
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS premium_resend (
                token TEXT PRIMARY KEY,
                user_id BIGINT,
                payload TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        ''')
        await conn.execute(
            'INSERT INTO premium_resend(token, user_id, payload) VALUES($1,$2,$3)',
            token, int(user_id), payload,
        )
        # Lightweight TTL cleanup (only runs when we store; cheap)
        await conn.execute(
            "DELETE FROM premium_resend WHERE created_at < NOW() - INTERVAL '5 minutes'"
        )
    return token


async def store_secure_msg(token, sender_id, target_id, target_name, text):
    """Persist a secure-chat message (one-shot, TTL 24h)."""
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS secure_msgs (
                token TEXT PRIMARY KEY,
                sender_id BIGINT NOT NULL,
                target_id BIGINT NOT NULL,
                target_name TEXT,
                text TEXT NOT NULL,
                views INT DEFAULT 0,
                published BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        ''')
        try:
            await conn.execute("ALTER TABLE secure_msgs ADD COLUMN IF NOT EXISTS target_name TEXT")
            # Existing messages remain valid for their original 24-hour TTL.
            await conn.execute("ALTER TABLE secure_msgs ADD COLUMN IF NOT EXISTS published BOOLEAN NOT NULL DEFAULT TRUE")
        except Exception:
            pass
        await conn.execute(
            'INSERT INTO secure_msgs(token, sender_id, target_id, target_name, text, published) VALUES($1,$2,$3,$4,$5,FALSE)',
            token, int(sender_id), int(target_id), target_name, text,
        )
        try:
            await conn.execute(
                "DELETE FROM secure_msgs WHERE (published = FALSE AND created_at < NOW() - INTERVAL '6 hours') OR (published = TRUE AND created_at < NOW() - INTERVAL '24 hours')"
            )
        except Exception:
            pass


async def mark_secure_published(token, sender_id):
    """Keep an inline message only after its owner actually selects the result."""
    await init_db()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE secure_msgs SET published = TRUE WHERE token = $1 AND sender_id = $2",
            token, int(sender_id),
        )
        return result.endswith("1")


async def get_secure_msg(token):
    await init_db()
    async with pool.acquire() as conn:
        try:
            row = await conn.fetchrow(
                'SELECT sender_id, target_id, target_name, text, views FROM secure_msgs WHERE token = $1',
                token,
            )
        except Exception:
            row = await conn.fetchrow(
                'SELECT sender_id, target_id, text, views FROM secure_msgs WHERE token = $1',
                token,
            )
    if not row:
        return None
    return {
        'sender_id': int(row['sender_id']),
        'target_id': int(row['target_id']),
        'target_name': (row.get('target_name') if hasattr(row, 'get') else None) or 'کاربر',
        'text': row['text'],
        'views': int(row['views'] or 0),
    }


async def mark_secure_viewed(token):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute(
            'UPDATE secure_msgs SET views = COALESCE(views, 0) + 1 WHERE token = $1',
            token,
        )


async def delete_secure_msg(token):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM secure_msgs WHERE token = $1', token)


async def pop_premium_send(token):
    """Retrieve + delete a pending premium send (one-shot)."""
    import json as _json
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            'SELECT payload FROM premium_resend WHERE token = $1', token
        )
        if not row:
            return None
        await conn.execute('DELETE FROM premium_resend WHERE token = $1', token)
    try:
        return _json.loads(row['payload'])
    except Exception:
        return None


async def add_premium_emoji(user_id, trigger, document_id, emoji):
    """Register/replace trigger -> premium emoji mapping."""
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO premium_emoji_map (user_id, trigger, document_id, emoji)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (user_id, trigger) DO UPDATE
            SET document_id = EXCLUDED.document_id, emoji = EXCLUDED.emoji
        ''', user_id, trigger, int(document_id), emoji or '')
    _invalidate_cache(user_id)


async def remove_premium_emoji(user_id, trigger):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM premium_emoji_map WHERE user_id = $1 AND trigger = $2', user_id, trigger)
    _invalidate_cache(user_id)


async def get_premium_trigger_on(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT premium_trigger_on FROM user_config WHERE user_id = $1', user_id)
        return bool(row['premium_trigger_on']) if row and row['premium_trigger_on'] is not None else True


async def toggle_premium_trigger(user_id):
    _invalidate_cache(user_id)
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        row = await conn.fetchrow('SELECT premium_trigger_on FROM user_config WHERE user_id = $1', user_id)
        cur = row['premium_trigger_on'] if row and row['premium_trigger_on'] is not None else 1
        new = 0 if cur else 1
        await conn.execute('UPDATE user_config SET premium_trigger_on = $1 WHERE user_id = $2', new, user_id)
        return bool(new)


async def get_premium_emojis(user_id):
    """Return {trigger: (document_id, emoji_char)} for a user."""
    await init_db()
    async with pool.acquire() as conn:
        rows = await conn.fetch('SELECT trigger, document_id, emoji FROM premium_emoji_map WHERE user_id = $1', user_id)
    out = {}
    for r in rows:
        try:
            out[r['trigger']] = (int(r['document_id']), r['emoji'] or '')
        except Exception:
            continue
    return out

async def deduct_yaqoot(user_id, amount):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET yaqoot_balance = COALESCE(yaqoot_balance, 0) - $1, last_deduction = CURRENT_TIMESTAMP WHERE user_id = $2', amount, user_id)

async def add_mandatory_channel(chat_id: int, title: str, link: str, added_by: int):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute(
            '''INSERT INTO mandatory_channels (chat_id, title, link, added_by)
               VALUES ($1, $2, $3, $4)
               ON CONFLICT (chat_id) DO UPDATE SET title = $2, link = $3, added_by = $4''',
            int(chat_id), title or '', link or '', int(added_by),
        )


async def remove_mandatory_channel(chat_id: int):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM mandatory_channels WHERE chat_id = $1', int(chat_id))


async def list_mandatory_channels():
    await init_db()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            'SELECT chat_id, title, link, added_by, added_at FROM mandatory_channels ORDER BY added_at ASC'
        )
    return [dict(r) for r in rows]


async def get_setting(user_id, col, default=None):
    await init_db()
    allowed = {"secretary_on","secretary_text","lock_pv","always_online","always_typing","auto_seen"}
    if col not in allowed:
        raise ValueError("bad col")
    tbl = 'user_texts' if col == 'secretary_text' else 'user_config'
    async with pool.acquire() as conn:
        row = await conn.fetchrow(f"SELECT {col} FROM {tbl} WHERE user_id = $1", user_id)
        return row[col] if row and row[col] is not None else default

async def set_secretary_persona(user_id, persona):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_texts(conn, user_id)
        await conn.execute('UPDATE user_texts SET secretary_persona = $1 WHERE user_id = $2', persona, user_id)


async def get_secretary_persona(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT secretary_persona FROM user_texts WHERE user_id = $1', user_id)
        return row['secretary_persona'] if row and row['secretary_persona'] else None


async def set_jesus_persona(user_id, persona):
    """Persist this user's Jesus AI persona independently of other accounts."""
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_texts(conn, user_id)
        await conn.execute(
            'UPDATE user_texts SET jesus_persona = $1 WHERE user_id = $2',
            persona, user_id,
        )


async def get_jesus_persona(user_id):
    """Load this user's Jesus AI persona; default to the standard persona."""
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            'SELECT jesus_persona FROM user_texts WHERE user_id = $1', user_id
        )
    return row['jesus_persona'] if row and row['jesus_persona'] else 'جیزس'


async def set_secretary_smart(user_id, is_on):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET secretary_smart = $1 WHERE user_id = $2', int(bool(is_on)), user_id)


async def get_secretary_smart(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT secretary_smart FROM user_config WHERE user_id = $1', user_id)
        return bool(row['secretary_smart']) if row and row['secretary_smart'] else False


async def set_setting(user_id, col, value):
    await init_db()
    allowed = {"secretary_on","secretary_text","lock_pv","always_online","always_typing","auto_seen"}
    if col not in allowed:
        raise ValueError("bad col")
    async with pool.acquire() as conn:
        if col == 'secretary_text':
            await _ensure_texts(conn, user_id)
            await conn.execute("UPDATE user_texts SET secretary_text = $1 WHERE user_id = $2", value, user_id)
        else:
            await _ensure_cfg(conn, user_id)
            await conn.execute(f"UPDATE user_config SET {col} = $1 WHERE user_id = $2", value, user_id)

async def toggle_setting(user_id, col):
    cur = await get_setting(user_id, col, 0)
    new = 0 if cur else 1
    await set_setting(user_id, col, new)
    return bool(new)

async def add_muted(user_id, target_id):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET muted_users = array_append(COALESCE(muted_users, \'{}\'), $1) WHERE user_id = $2 AND NOT ($1 = ANY(COALESCE(muted_users, \'{}\')))', target_id, user_id)

async def remove_muted(user_id, target_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE user_config SET muted_users = array_remove(COALESCE(muted_users, \'{}\'), $1) WHERE user_id = $2', target_id, user_id)

async def get_muted(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT muted_users FROM user_config WHERE user_id = $1', user_id)
        return list(row['muted_users'] or []) if row else []

async def is_muted(user_id, target_id):
    m = await get_muted(user_id)
    return target_id in m


# ── Enemies & curses: ESSENTIAL user data → stored in the configured Postgres (any provider) ──
async def add_enemy(user_id, enemy_id, enemy_name):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO enemies (user_id, enemy_id, enemy_name) VALUES ($1, $2, $3)
            ON CONFLICT (user_id, enemy_id) DO UPDATE SET enemy_name = $3
        ''', user_id, enemy_id, enemy_name)

async def remove_enemy(user_id, enemy_id):
    """Delete an enemy row. Tries the exact id plus sign-flipped variants so
    removal works regardless of how the id was stored (user vs channel)."""
    await init_db()
    try:
        eid = int(enemy_id)
    except Exception:
        eid = enemy_id
    cands = [eid]
    if isinstance(eid, int):
        for c in (abs(eid), -abs(eid)):
            if c not in cands:
                cands.append(c)
    async with pool.acquire() as conn:
        status = await conn.execute(
            'DELETE FROM enemies WHERE user_id = $1 AND enemy_id = ANY($2::bigint[])',
            user_id, cands,
        )
        try:
            deleted = int(str(status).split()[-1])
        except Exception:
            deleted = None
        return deleted

async def get_enemies(user_id):
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch(
            'SELECT enemy_id, enemy_name FROM enemies WHERE user_id = $1 ORDER BY created_at DESC',
            user_id,
        )

async def is_enemy(user_id, enemy_id):
    await init_db()
    try:
        eid = int(enemy_id)
    except Exception:
        eid = enemy_id
    cands = [eid]
    if isinstance(eid, int):
        for c in (abs(eid), -abs(eid)):
            if c not in cands:
                cands.append(c)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            'SELECT 1 FROM enemies WHERE user_id = $1 AND enemy_id = ANY($2::bigint[]) LIMIT 1',
            user_id, cands,
        )
        return row is not None


async def add_curse(user_id, text):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('INSERT INTO curses (user_id, text) VALUES ($1, $2)', user_id, text)

async def get_curses(user_id):
    await init_db()
    async with pool.acquire() as conn:
        rows = await conn.fetch('SELECT text FROM curses WHERE user_id = $1', user_id)
        return [r['text'] for r in rows]

async def remove_curse(user_id, text):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM curses WHERE user_id = $1 AND text = $2', user_id, text)

async def clear_curses(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM curses WHERE user_id = $1', user_id)


# ── Jesus permanent notes (long-term memory) ──
async def add_jesus_note(user_id, text):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO jesus_notes (user_id, text) VALUES ($1, $2)',
            user_id, text,
        )


async def clear_all_jesus_state():
    """Wipe all Jesus permanent notes, persona, and interaction state (one-time reset)."""
    await init_db()
    async with pool.acquire() as conn:
        try:
            await conn.execute('DELETE FROM jesus_notes')
        except Exception:
            pass
        for _col, _val in (
            ('jesus_persona', None),
            ('jesus_interact_on', 0),
            ('jesus_interact_chat', None),
            ('jesus_interact_mode', None),
            ('jesus_interact_target', None),
            ('jesus_interact_target_name', None),
            ('jesus_interact_directive', None),
            ('jesus_interact_family', 0),
            ('jesus_interact_expires', None),
            ('jesus_interact_ttl', None),
        ):
            try:
                await conn.execute(f'UPDATE user_config SET {_col} = $1', _val)
            except Exception:
                pass


async def get_jesus_notes(user_id):
    await init_db()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            'SELECT id, text, created_at FROM jesus_notes WHERE user_id = $1 ORDER BY id ASC',
            user_id,
        )
        return [dict(r) for r in rows]


async def delete_jesus_note(user_id, note_id):
    await init_db()
    async with pool.acquire() as conn:
        status = await conn.execute(
            'DELETE FROM jesus_notes WHERE user_id = $1 AND id = $2',
            user_id, note_id,
        )
        try:
            return int(str(status).split()[-1]) > 0
        except Exception:
            return False


async def delete_jesus_note_by_index(user_id, index):
    """Delete the N-th note (1-based, ordered by id) for this user."""
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            'SELECT id FROM jesus_notes WHERE user_id = $1 ORDER BY id ASC OFFSET $2 LIMIT 1',
            user_id, max(0, int(index) - 1),
        )
        if not row:
            return False
        status = await conn.execute(
            'DELETE FROM jesus_notes WHERE user_id = $1 AND id = $2',
            user_id, row['id'],
        )
        try:
            return int(str(status).split()[-1]) > 0
        except Exception:
            return False




# ── Jesus short-term conversation memory (1 hour, per owner + per sender) ──
async def jesus_memory_append(owner_id, sender_id, role, content, ttl_seconds=3600):
    """Append one turn to the private 1-hour memory of a sender chatting with Jesus."""
    if not owner_id or not sender_id:
        return
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO jesus_chat_memory (owner_id, sender_id, role, content) '
            'VALUES ($1, $2, $3, $4)',
            int(owner_id), int(sender_id), str(role)[:16], str(content or '')[:4000],
        )
        # Prune everything older than the 1-hour window for this pair.
        try:
            await conn.execute(
                "DELETE FROM jesus_chat_memory WHERE owner_id = $1 AND sender_id = $2 "
                "AND created_at < NOW() - ($3 * INTERVAL '1 second')",
                int(owner_id), int(sender_id), int(ttl_seconds),
            )
        except Exception:
            pass


async def jesus_memory_get(owner_id, sender_id, ttl_seconds=3600, limit=24):
    """Return this sender's last turns (within 1 hour) with Jesus, oldest first."""
    if not owner_id or not sender_id:
        return []
    await init_db()
    async with pool.acquire() as conn:
        rows = None
        try:
            rows = await conn.fetch(
                "SELECT role, content, created_at FROM jesus_chat_memory "
                "WHERE owner_id = $1 AND sender_id = $2 "
                "AND created_at >= NOW() - ($3 * INTERVAL '1 second') "
                "ORDER BY id DESC LIMIT $4",
                int(owner_id), int(sender_id), int(ttl_seconds), int(limit),
            )
        except Exception as _e1:
            # Fallback: no time filter — fetch recent rows and filter in Python.
            try:
                rows = await conn.fetch(
                    "SELECT role, content, created_at FROM jesus_chat_memory "
                    "WHERE owner_id = $1 AND sender_id = $2 "
                    "ORDER BY id DESC LIMIT $3",
                    int(owner_id), int(sender_id), int(limit),
                )
            except Exception as _e2:
                print(f"[DB-mem] get failed: {_e1} / {_e2}")
                return []
    out = []
    import datetime as _dtm
    _now = _dtm.datetime.now(_dtm.timezone.utc)
    for r in reversed(rows):
        # Python-side TTL filter (handles naive timestamps too).
        try:
            _ca = r['created_at']
            if _ca is not None:
                if getattr(_ca, 'tzinfo', None) is None:
                    _ca = _ca.replace(tzinfo=_dtm.timezone.utc)
                if (_now - _ca).total_seconds() > int(ttl_seconds):
                    continue
        except Exception:
            pass
        out.append({'role': r['role'], 'content': r['content']})
    return out


async def jesus_memory_clear(owner_id=None, sender_id=None):
    """Wipe short-term memory (all, or for one owner / one sender pair)."""
    await init_db()
    async with pool.acquire() as conn:
        try:
            if owner_id and sender_id:
                await conn.execute(
                    'DELETE FROM jesus_chat_memory WHERE owner_id = $1 AND sender_id = $2',
                    int(owner_id), int(sender_id),
                )
            elif owner_id:
                await conn.execute(
                    'DELETE FROM jesus_chat_memory WHERE owner_id = $1', int(owner_id),
                )
            else:
                await conn.execute('DELETE FROM jesus_chat_memory')
        except Exception:
            pass



async def deactivate_user(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET is_active = 0 WHERE user_id = $1', user_id)
    _invalidate_cache(user_id)


async def reset_session(user_id):
    """Wipe a user's stored session so they can log in again from scratch."""
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS session_invalid INTEGER DEFAULT 0')
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS session_invalid_reason TEXT')
        await conn.execute(
            'UPDATE users SET is_active = 0, session_string = NULL, '
            'session_invalid = 0, session_invalid_reason = NULL WHERE user_id = $1',
            user_id,
        )
    _invalidate_cache(user_id)





async def set_panel_chat_id(user_id, chat_id):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET panel_chat_id = $1 WHERE user_id = $2', chat_id, user_id)

async def set_tabchi_active(user_id, active):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET tabchi_active = $1 WHERE user_id = $2', 1 if active else 0, user_id)

async def get_tabchi_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT tabchi_active FROM user_config WHERE user_id = $1', user_id)
        return bool(row['tabchi_active']) if row and row['tabchi_active'] else False

async def set_tabchi_text(user_id, text):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_texts(conn, user_id)
        await conn.execute('UPDATE user_texts SET tabchi_text = $1 WHERE user_id = $2', text, user_id)

async def get_tabchi_text(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT tabchi_text FROM user_texts WHERE user_id = $1', user_id)
        return row['tabchi_text'] if row and row['tabchi_text'] else None

async def set_tabchi_interval(user_id, interval):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET tabchi_interval = $1 WHERE user_id = $2', interval, user_id)

async def get_tabchi_interval(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT tabchi_interval FROM user_config WHERE user_id = $1', user_id)
        return row['tabchi_interval'] if row and row['tabchi_interval'] else None

async def set_tabchi_target(user_id, target, title):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await conn.execute('UPDATE user_config SET tabchi_target = $1, tabchi_target_title = $2 WHERE user_id = $3', target, title, user_id)

async def get_tabchi_target(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT tabchi_target FROM user_config WHERE user_id = $1', user_id)
        return row['tabchi_target'] if row and row['tabchi_target'] else None

async def get_tabchi_target_title(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT tabchi_target_title FROM user_config WHERE user_id = $1', user_id)
        return row['tabchi_target_title'] if row and row['tabchi_target_title'] else "تنظیم نشده"

# ── Tabchi banner: stored as a MESSAGE REFERENCE in Saved Messages ──
# The image bytes never enter Neon. We only keep a tiny pointer:
#   (msg_id, msg_chat_id) + kind/name + optional caption text.
async def set_tabchi_banner_ref(user_id, msg_id, msg_chat, kind, name, text):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_cfg(conn, user_id)
        await _ensure_texts(conn, user_id)
        await conn.execute(
            'UPDATE user_config SET tabchi_banner_msg_id = $1, tabchi_banner_msg_chat = $2, '
            'tabchi_banner_kind = $3, tabchi_banner_name = $4 WHERE user_id = $5',
            msg_id, msg_chat, kind, name, user_id,
        )
        await conn.execute(
            'UPDATE user_texts SET tabchi_banner_text = $1 WHERE user_id = $2',
            text, user_id,
        )


async def clear_tabchi_banner(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute(
            'UPDATE user_config SET tabchi_banner_msg_id = NULL, tabchi_banner_msg_chat = NULL, '
            'tabchi_banner_kind = NULL, tabchi_banner_name = NULL WHERE user_id = $1',
            user_id,
        )
        await conn.execute(
            'UPDATE user_texts SET tabchi_banner_text = NULL WHERE user_id = $1',
            user_id,
        )


async def get_tabchi_banner(user_id):
    """Return banner metadata OR None.

    Shape: {'msg_id': int|None, 'msg_chat': int|None, 'kind': str,
            'name': str|None, 'text': str|None}
    When msg_id is None the caller must fall back to caption-only.
    """
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            'SELECT c.tabchi_banner_msg_id, c.tabchi_banner_msg_chat, '
            'c.tabchi_banner_kind, c.tabchi_banner_name, t.tabchi_banner_text '
            'FROM user_config c LEFT JOIN user_texts t ON t.user_id = c.user_id '
            'WHERE c.user_id = $1',
            user_id,
        )
    if not row:
        return None
    if row['tabchi_banner_msg_id'] is None and not row['tabchi_banner_text']:
        return None
    return {
        'msg_id': int(row['tabchi_banner_msg_id']) if row['tabchi_banner_msg_id'] else None,
        'msg_chat': int(row['tabchi_banner_msg_chat']) if row['tabchi_banner_msg_chat'] else None,
        'kind': row['tabchi_banner_kind'] or 'photo',
        'name': row['tabchi_banner_name'],
        'text': row['tabchi_banner_text'],
    }


def _gen_target_code(chat_id: str) -> str:
    import hashlib as _h
    return _h.sha1(str(chat_id).encode()).hexdigest()[:6].upper()


async def get_tabchi_targets(user_id):
    import json as _json
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT tabchi_targets FROM user_texts WHERE user_id = $1', user_id)
        if not row or not row['tabchi_targets']:
            return []
        try:
            data = _json.loads(row['tabchi_targets'])
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return []


async def set_tabchi_targets(user_id, targets):
    import json as _json
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_texts(conn, user_id)
        await conn.execute(
            'UPDATE user_texts SET tabchi_targets = $1 WHERE user_id = $2',
            _json.dumps(targets, ensure_ascii=False), user_id,
        )


async def add_tabchi_target(user_id, chat_id, title):
    targets = await get_tabchi_targets(user_id)
    cid = str(chat_id)
    for t in targets:
        if str(t.get('id')) == cid:
            return t
    base = _gen_target_code(cid)
    code = base
    existing = {str(t.get('code', '')).upper() for t in targets}
    suffix = 0
    while code.upper() in existing:
        suffix += 1
        code = f"{base}{suffix}"
    t = {'id': cid, 'title': title, 'code': code}
    targets.append(t)
    await set_tabchi_targets(user_id, targets)
    return t


async def remove_tabchi_target(user_id, key):
    targets = await get_tabchi_targets(user_id)
    k = str(key).strip().upper()
    removed = None
    kept = []
    for t in targets:
        if str(t.get('code', '')).upper() == k or str(t.get('id')) == k:
            removed = t
            continue
        kept.append(t)
    if removed:
        await set_tabchi_targets(user_id, kept)
    return removed


async def clear_tabchi_targets(user_id):
    await set_tabchi_targets(user_id, [])


# ── Panel thumbnails: local store (base64 was bloating Neon) ──
async def set_panel_thumb_template(user_id, b64):
    from bot import local_store as _ls
    await _ls.set(f"thumb_tpl:{user_id}", b64)

async def get_panel_thumb_template(user_id):
    from bot import local_store as _ls
    return await _ls.get(f"thumb_tpl:{user_id}")

async def clear_panel_thumb_template(user_id):
    from bot import local_store as _ls
    await _ls.delete(f"thumb_tpl:{user_id}")

async def set_panel_thumb_circle(user_id, circle):
    from bot import local_store as _ls
    await _ls.set(f"thumb_circ:{user_id}", circle)

async def get_panel_thumb_circle(user_id):
    from bot import local_store as _ls
    val = await _ls.get(f"thumb_circ:{user_id}")
    return val if val else '0.5,0.5,0.28'


async def set_global_setting(key, value):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO global_settings (key, value) VALUES ($1, $2)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        ''', key, value)


async def get_global_setting(key, default=None):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT value FROM global_settings WHERE key = $1', key)
        return row['value'] if row and row['value'] is not None else default


async def get_panel_chat_id(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT panel_chat_id FROM user_config WHERE user_id = $1', user_id)
        return int(row['panel_chat_id']) if row and row['panel_chat_id'] else None


# ── Single-instance guards ─────────────────────────────────────────
# 1) Advisory lock so only ONE process polls the management bot.
POLL_LOCK_KEY = 913_570_001
POLL_LOCK_CONN = None


async def try_acquire_poll_lock():
    """Try to become the single management-bot poller. Returns True if we own it.
    Uses a dedicated connection because the lock is session-scoped."""
    global POLL_LOCK_CONN
    await init_db()
    if POLL_LOCK_CONN is not None and not POLL_LOCK_CONN.is_closed():
        try:
            return await POLL_LOCK_CONN.fetchval(
                "SELECT pg_try_advisory_lock($1)", POLL_LOCK_KEY
            )
        except Exception:
            try:
                await POLL_LOCK_CONN.close()
            except Exception:
                pass
            POLL_LOCK_CONN = None
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(_active_db_url["url"], timeout=15), timeout=20
        )
        ok = await conn.fetchval("SELECT pg_try_advisory_lock($1)", POLL_LOCK_KEY)
        if ok:
            POLL_LOCK_CONN = conn
            return True
        await conn.close()
        return False
    except Exception as e:
        print(f"[LOCK] poll lock acquire failed: {type(e).__name__}: {e}")
        return False


def has_poll_lock() -> bool:
    """Return True if this process currently holds the management polling lock."""
    try:
        return POLL_LOCK_CONN is not None and not POLL_LOCK_CONN.is_closed()
    except Exception:
        return False


async def release_poll_lock():
    global POLL_LOCK_CONN
    if POLL_LOCK_CONN is None:
        return
    try:
        await POLL_LOCK_CONN.execute("SELECT pg_advisory_unlock($1)", POLL_LOCK_KEY)
    except Exception:
        pass
    try:
        await POLL_LOCK_CONN.close()
    except Exception:
        pass
    POLL_LOCK_CONN = None


# ── Poller heartbeat + stale-lock recovery ─────────────────────────
# The poller writes a timestamp every 15s. If another instance holds the
# advisory lock but its heartbeat is stale, the holder is a dead/zombie
# process: we terminate its DB backend so the lock is released and we can
# take over. Prevents "Another instance holds the polling lock" from
# wedging the bot forever after a hard crash/redeploy.
POLLER_HEARTBEAT_KEY = 'poller_heartbeat'
POLLER_STALE_SECONDS = 90


async def write_poller_heartbeat():
    try:
        await set_global_setting(POLLER_HEARTBEAT_KEY, str(int(time.time())))
    except Exception:
        pass


async def poller_heartbeat_age() -> float:
    try:
        val = await get_global_setting(POLLER_HEARTBEAT_KEY)
        if val is None:
            return 999999.0
        return max(0.0, time.time() - int(val))
    except Exception:
        return 999999.0


async def terminate_stale_poll_lock_holders() -> int:
    """Terminate other Postgres backends currently holding the advisory lock.

    Called only when we fail to acquire the lock AND the poller heartbeat is
    stale. Returns the number of backends terminated.
    """
    n = 0
    try:
        await init_db()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT l.pid FROM pg_locks l "
                "WHERE l.locktype = 'advisory' AND l.objid = $1 "
                "AND l.pid <> pg_backend_pid()",
                POLL_LOCK_KEY,
            )
            for row in rows:
                pid = int(row['pid'])
                try:
                    await conn.execute("SELECT pg_terminate_backend($1)", pid)
                    n += 1
                except Exception:
                    pass
    except Exception as e:
        print(f"[LOCK] terminate_stale_poll_lock_holders failed: {type(e).__name__}: {e}")
    return n


# 2) Selfbot ownership: only one host may run each user's session at a time.
# A row is 'owned' if the heartbeat is fresh (< STALE_AFTER seconds).
# Was 45s → 180s: heartbeat runs every 20s, so 180s gives a wide safety margin
# and prevents a slow host from losing its claim mid-flight (which triggered
# AuthKeyDuplicatedError and looked like "random selfbot disconnect").
SELFBOT_OWNER_STALE = 180


async def claim_selfbot(user_id, host_id, force=False):
    """Claim (or renew) this user's selfbot. Returns True if we now own it.

    If force=True, ignore any existing owner. Used when:
      - the admin selfbot is started by the process that holds the polling lock
        (by design only one such process exists), or
      - a user explicitly presses the Start button in the panel."""
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_runtime(conn, user_id)
        if not force:
            row = await conn.fetchrow(
                'SELECT owner, EXTRACT(EPOCH FROM (NOW() - owner_ts)) AS age '
                'FROM selfbot_runtime WHERE user_id = $1',
                user_id,
            )
            if row and row['owner'] and row['owner'] != host_id:
                age = row['age'] if row['age'] is not None else 999999
                if age < SELFBOT_OWNER_STALE:
                    return False
        await conn.execute(
            'UPDATE selfbot_runtime SET owner = $1, owner_ts = NOW() WHERE user_id = $2',
            host_id, user_id,
        )
        return True


async def renew_selfbot(user_id, host_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute(
            'UPDATE selfbot_runtime SET owner_ts = NOW() '
            'WHERE user_id = $1 AND owner = $2',
            user_id, host_id,
        )


async def release_selfbot(user_id, host_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute(
            'UPDATE selfbot_runtime SET owner = NULL, owner_ts = NULL '
            'WHERE user_id = $1 AND owner = $2',
            user_id, host_id,
        )


async def selfbot_is_owned_elsewhere(user_id, host_id):
    await init_db()
    async with pool.acquire() as conn:
        await _ensure_runtime(conn, user_id)
        row = await conn.fetchrow(
            'SELECT owner, EXTRACT(EPOCH FROM (NOW() - owner_ts)) AS age '
            'FROM selfbot_runtime WHERE user_id = $1',
            user_id,
        )
        if not row or not row['owner']:
            return False
        if row['owner'] == host_id:
            return False
        age = row['age'] if row['age'] is not None else 999999
        return age < SELFBOT_OWNER_STALE



