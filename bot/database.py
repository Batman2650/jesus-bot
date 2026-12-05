import asyncpg
import os
import asyncio
from cryptography.fernet import Fernet

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Generate a key (in production, keep this in .env)
def _derive_stable_key() -> str:
    """Derive a stable Fernet key from an env-based secret so sessions survive restarts
    even when ENCRYPTION_KEY is not explicitly set."""
    import hashlib, base64
    seed = (os.getenv("ENCRYPTION_KEY_SEED")
            or os.getenv("BOT_TOKEN")
            or os.getenv("SESSION_STRING")
            or os.getenv("DATABASE_URL")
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

pool = None
_init_lock = asyncio.Lock()

async def init_db():
    global pool
    if pool is not None:
        return
    async with _init_lock:
        if pool is not None:
            return
        # Memory-tuned pool: lower footprint for 512MB hosts (Render free / Enzonic free).
        # Override with DB_POOL_MIN / DB_POOL_MAX env if you need more concurrency.
        _pmin = int(os.getenv("DB_POOL_MIN", "1"))
        _pmax = int(os.getenv("DB_POOL_MAX", "6"))
        pool = await asyncpg.create_pool(
            DB_URL,
            min_size=_pmin,
            max_size=_pmax,
            statement_cache_size=0,
            command_timeout=15,
        )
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
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # Add last_deduction if it doesn't exist (for existing tables)
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS last_deduction TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS meow_chat_id TEXT')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS meow_chat_title TEXT')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS meow_active INTEGER DEFAULT 0')
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS fishing_active INTEGER DEFAULT 0")
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS fishing_interval TEXT")
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_active INTEGER DEFAULT 0")
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_announce INTEGER DEFAULT 0")
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_scanning INTEGER DEFAULT 0")
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS meow_interval TEXT')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS calc_on INTEGER DEFAULT 1')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS trans_on INTEGER DEFAULT 1')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS g_deleted INTEGER DEFAULT 1')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS g_selfdestruct INTEGER DEFAULT 1')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS g_edited INTEGER DEFAULT 1')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS secretary_on INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS secretary_text TEXT')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS lock_pv INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS always_online INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS always_typing INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS auto_seen INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS muted_users BIGINT[] DEFAULT \'{}\'')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_layout TEXT')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_attack_active INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_limit INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_limit_prompt INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_scan_state TEXT')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_layouts_list TEXT')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_attack_count INTEGER DEFAULT 0')
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_cup_max INTEGER DEFAULT 0')
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_attack_stage TEXT DEFAULT 'idle'")
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_repair_mode TEXT DEFAULT 'wait'")
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_attack_stage TEXT DEFAULT 'idle'")
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS khamenei_repair_mode TEXT DEFAULT 'wait'")
            await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS panel_chat_id BIGINT')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS khamenei_allies (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    name TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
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

async def add_user(user_id, username, first_name):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, username, first_name) VALUES ($1, $2, $3)
            ON CONFLICT (user_id) DO UPDATE SET username = $2, first_name = $3
        ''', user_id, username, first_name)

async def get_user(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT * FROM users WHERE user_id = $1', user_id)
        return row

async def get_decrypted_session(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT session_string FROM users WHERE user_id = $1', user_id)
        if row and row['session_string']:
            try:
                return cipher_suite.decrypt(row['session_string'].encode()).decode()
            except Exception as dec_exc:
                # Most common cause: ENCRYPTION_KEY changed (env not set -> temp key generated)
                print(f"[DB] session decrypt failed for {user_id} ({type(dec_exc).__name__}); user must re-login. "
                      f"Set a STABLE ENCRYPTION_KEY env on Render to prevent this.")
                try:
                    async with pool.acquire() as c2:
                        await c2.execute('UPDATE users SET is_active = 0 WHERE user_id = $1', user_id)
                except Exception:
                    pass
                return None
        return None

async def set_user_phone(user_id, phone):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET phone_number = $1 WHERE user_id = $2', phone, user_id)

async def get_yaqoot(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT yaqoot_balance FROM users WHERE user_id = $1', user_id)
        return row['yaqoot_balance'] if row else 0

async def add_yaqoot(user_id, amount):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, yaqoot_balance) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET yaqoot_balance = users.yaqoot_balance + $2
        ''', user_id, amount)

async def save_session(user_id, session_string):
    await init_db()
    encrypted_session = cipher_suite.encrypt(session_string.encode()).decode()
    async with pool.acquire() as conn:
        # UPSERT: create row if it doesn't exist (common after 2FA login)
        await conn.execute('''
            INSERT INTO users (user_id, session_string, is_active, last_deduction)
            VALUES ($1, $2, 1, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id) DO UPDATE
            SET session_string = EXCLUDED.session_string,
                is_active = 1,
                last_deduction = COALESCE(users.last_deduction, CURRENT_TIMESTAMP)
        ''', user_id, encrypted_session)

async def set_user_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET is_active = $1 WHERE user_id = $2', is_active, user_id)

async def set_meow_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS meow_active INTEGER DEFAULT 0')
        await conn.execute('UPDATE users SET meow_active = $1 WHERE user_id = $2', is_active, user_id)

async def get_meow_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT meow_active FROM users WHERE user_id = $1', user_id)
        return bool(row['meow_active']) if row and row['meow_active'] else False

async def get_all_meow_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT user_id, meow_chat_id, meow_chat_title FROM users WHERE meow_active = 1')

async def set_meow_interval(user_id, interval_str):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS meow_interval TEXT')
        await conn.execute('UPDATE users SET meow_interval = $1 WHERE user_id = $2', interval_str, user_id)

async def set_fishing_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS fishing_active INTEGER DEFAULT 0')
        await conn.execute('UPDATE users SET fishing_active = $1 WHERE user_id = $2', is_active, user_id)

async def get_fishing_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT fishing_active FROM users WHERE user_id = $1', user_id)
        return bool(row['fishing_active']) if row and row['fishing_active'] else False

FISH_RARITIES = ("legendary", "epic", "rare", "common")
FISH_MODES = ("sell", "cat", "fridge")

async def set_fish_mode(user_id, rarity, mode):
    await init_db()
    if rarity not in FISH_RARITIES:
        return
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS fish_mode_" + rarity + " TEXT")
        await conn.execute(f"UPDATE users SET fish_mode_{rarity} = $1 WHERE user_id = $2", mode, user_id)

async def get_fish_modes(user_id):
    await init_db()
    async with pool.acquire() as conn:
        for r in FISH_RARITIES:
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS fish_mode_" + r + " TEXT")
        row = await conn.fetchrow("SELECT fish_mode_legendary, fish_mode_epic, fish_mode_rare, fish_mode_common FROM users WHERE user_id = $1", user_id)
        out = {}
        for r in FISH_RARITIES:
            v = row['fish_mode_' + r] if row else None
            out[r] = v or "sell"
        return out


async def get_all_fishing_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT user_id, meow_chat_id, meow_chat_title FROM users WHERE fishing_active = 1')

async def set_fishing_interval(user_id, interval_str):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS fishing_interval TEXT')
        await conn.execute('UPDATE users SET fishing_interval = $1 WHERE user_id = $2', interval_str, user_id)

async def get_fishing_interval(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT fishing_interval FROM users WHERE user_id = $1', user_id)
        return row['fishing_interval'] if row and row['fishing_interval'] else None

async def set_save_cat_active(user_id, is_active):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_active INTEGER DEFAULT 0")
        await conn.execute("UPDATE users SET save_cat_active = $1 WHERE user_id = $2", is_active, user_id)

async def get_save_cat_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_active INTEGER DEFAULT 0")
        row = await conn.fetchrow("SELECT save_cat_active FROM users WHERE user_id = $1", user_id)
        return bool(row['save_cat_active']) if row and row['save_cat_active'] else False

async def set_save_cat_scanning(user_id, on):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_scanning INTEGER DEFAULT 0")
        await conn.execute("UPDATE users SET save_cat_scanning = $1 WHERE user_id = $2", on, user_id)

async def get_save_cat_scanning(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_scanning INTEGER DEFAULT 0")
        row = await conn.fetchrow("SELECT save_cat_scanning FROM users WHERE user_id = $1", user_id)
        return bool(row['save_cat_scanning']) if row and row['save_cat_scanning'] else False

async def set_save_cat_announce(user_id, on):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_announce INTEGER DEFAULT 0")
        await conn.execute("UPDATE users SET save_cat_announce = $1 WHERE user_id = $2", on, user_id)

async def get_save_cat_announce(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS save_cat_announce INTEGER DEFAULT 0")
        row = await conn.fetchrow("SELECT save_cat_announce FROM users WHERE user_id = $1", user_id)
        return bool(row['save_cat_announce']) if row and row['save_cat_announce'] else False

async def get_all_save_cat_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch("SELECT user_id FROM users WHERE save_cat_active = 1")

async def get_meow_interval(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT meow_interval FROM users WHERE user_id = $1', user_id)
        return row['meow_interval'] if row and row['meow_interval'] else None

async def set_meow_target_db(user_id, chat_id, chat_title):
    await init_db()
    async with pool.acquire() as conn:
        # Ensure user exists before updating
        await conn.execute('''
            INSERT INTO users (user_id, meow_chat_id, meow_chat_title) VALUES ($1, $2, $3)
            ON CONFLICT (user_id) DO UPDATE SET meow_chat_id = $2, meow_chat_title = $3
        ''', user_id, chat_id, chat_title)

async def get_meow_target_db(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT meow_chat_id, meow_chat_title FROM users WHERE user_id = $1', user_id)
        if row and row['meow_chat_id']:
            return {"chat_id": row['meow_chat_id'], "chat_title": row['meow_chat_title']}
        return None

async def get_feature_flags(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT calc_on, trans_on, g_deleted, g_selfdestruct, g_edited FROM users WHERE user_id = $1",
            user_id,
        )
        if not row:
            return {"calc_on": True, "trans_on": True, "g_deleted": True, "g_selfdestruct": True, "g_edited": True}
        return {
            "calc_on": bool(row["calc_on"]),
            "trans_on": bool(row["trans_on"]),
            "g_deleted": bool(row["g_deleted"]),
            "g_selfdestruct": bool(row["g_selfdestruct"]),
            "g_edited": bool(row["g_edited"]),
        }


async def toggle_feature(user_id, column, default=1):
    """Flip a boolean feature column for a user. Returns new value."""
    await init_db()
    allowed = {"calc_on", "trans_on", "g_deleted", "g_selfdestruct", "g_edited"}
    if column not in allowed:
        raise ValueError("bad column")
    async with pool.acquire() as conn:
        # ensure row exists
        await conn.execute('INSERT INTO users (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING', user_id)
        row = await conn.fetchrow(f"SELECT {column} FROM users WHERE user_id = $1", user_id)
        cur = row[column] if row else default
        new = 0 if cur else 1
        await conn.execute(f"UPDATE users SET {column} = $1 WHERE user_id = $2", new, user_id)
        return bool(new)


async def set_feature(user_id, column, value: bool):
    await init_db()
    allowed = {"calc_on", "trans_on", "g_deleted", "g_selfdestruct", "g_edited"}
    if column not in allowed:
        raise ValueError("bad column")
    async with pool.acquire() as conn:
        await conn.execute('INSERT INTO users (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING', user_id)
        await conn.execute(f"UPDATE users SET {column} = $1 WHERE user_id = $2", 1 if value else 0, user_id)


async def get_all_active_users():
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT * FROM users WHERE is_active = 1')

async def deduct_yaqoot(user_id, amount):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET yaqoot_balance = yaqoot_balance - $1, last_deduction = CURRENT_TIMESTAMP WHERE user_id = $2', amount, user_id)

async def get_setting(user_id, col, default=None):
    await init_db()
    allowed = {"secretary_on","secretary_text","lock_pv","always_online","always_typing","auto_seen"}
    if col not in allowed:
        raise ValueError("bad col")
    async with pool.acquire() as conn:
        row = await conn.fetchrow(f"SELECT {col} FROM users WHERE user_id = $1", user_id)
        return row[col] if row and row[col] is not None else default

async def set_setting(user_id, col, value):
    await init_db()
    allowed = {"secretary_on","secretary_text","lock_pv","always_online","always_typing","auto_seen"}
    if col not in allowed:
        raise ValueError("bad col")
    async with pool.acquire() as conn:
        await conn.execute('INSERT INTO users (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING', user_id)
        await conn.execute(f"UPDATE users SET {col} = $1 WHERE user_id = $2", value, user_id)

async def toggle_setting(user_id, col):
    cur = await get_setting(user_id, col, 0)
    new = 0 if cur else 1
    await set_setting(user_id, col, new)
    return bool(new)

async def add_muted(user_id, target_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('INSERT INTO users (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING', user_id)
        await conn.execute('UPDATE users SET muted_users = array_append(COALESCE(muted_users, \'{}\'), $1) WHERE user_id = $2 AND NOT ($1 = ANY(COALESCE(muted_users, \'{}\')))', target_id, user_id)

async def remove_muted(user_id, target_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET muted_users = array_remove(COALESCE(muted_users, \'{}\'), $1) WHERE user_id = $2', target_id, user_id)

async def get_muted(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT muted_users FROM users WHERE user_id = $1', user_id)
        return list(row['muted_users'] or []) if row else []

async def is_muted(user_id, target_id):
    m = await get_muted(user_id)
    return target_id in m


async def add_enemy(user_id, enemy_id, enemy_name):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO enemies (user_id, enemy_id, enemy_name) VALUES ($1, $2, $3)
            ON CONFLICT (user_id, enemy_id) DO UPDATE SET enemy_name = $3
        ''', user_id, enemy_id, enemy_name)

async def remove_enemy(user_id, enemy_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM enemies WHERE user_id = $1 AND enemy_id = $2', user_id, enemy_id)

async def get_enemies(user_id):
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT enemy_id, enemy_name FROM enemies WHERE user_id = $1 ORDER BY created_at DESC', user_id)

async def is_enemy(user_id, enemy_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT 1 FROM enemies WHERE user_id = $1 AND enemy_id = $2', user_id, enemy_id)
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

async def set_khamenei_layout(user_id, layout):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_layout) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_layout = EXCLUDED.khamenei_layout
        ''', user_id, layout)

async def get_khamenei_layout(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_layout FROM users WHERE user_id = $1', user_id)
        return row['khamenei_layout'] if row and row['khamenei_layout'] else None

async def get_khamenei_settings(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_layout, khamenei_limit, khamenei_attack_count, khamenei_attack_active, khamenei_limit_prompt, khamenei_scan_state FROM users WHERE user_id = $1', user_id)
        return row


async def deactivate_user(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('UPDATE users SET is_active = 0 WHERE user_id = $1', user_id)


async def set_khamenei_cup_max(user_id, cup):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_cup_max) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_cup_max = EXCLUDED.khamenei_cup_max
        ''', user_id, int(cup))

async def get_khamenei_cup_max(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_cup_max FROM users WHERE user_id = $1', user_id)
        return int(row['khamenei_cup_max']) if row and row['khamenei_cup_max'] else 0


async def set_khamenei_attack_count(user_id, count):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_attack_count) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_attack_count = EXCLUDED.khamenei_attack_count
        ''', user_id, int(count))

async def get_khamenei_attack_count(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_attack_count FROM users WHERE user_id = $1', user_id)
        return int(row['khamenei_attack_count']) if row and row['khamenei_attack_count'] else 0

async def reset_khamenei_attack_count(user_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_attack_count) VALUES ($1, 0)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_attack_count = 0
        ''', user_id)


async def set_khamenei_attack_active(user_id, active):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_attack_active) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_attack_active = EXCLUDED.khamenei_attack_active
        ''', user_id, 1 if active else 0)

async def get_khamenei_attack_active(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_attack_active FROM users WHERE user_id = $1', user_id)
        return bool(row['khamenei_attack_active']) if row and row['khamenei_attack_active'] else False

async def set_khamenei_attack_stage(user_id, stage):
    await init_db()
    allowed = {'idle', 'waiting_global', 'waiting_search', 'waiting_start', 'waiting_layout_choice', 'waiting_layout_name', 'waiting_buy_ammo', 'waiting_confirm', 'waiting_repair', 'repair_pending', 'done'}
    if stage not in allowed:
        raise ValueError('invalid attack stage')
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_attack_stage) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_attack_stage = EXCLUDED.khamenei_attack_stage
        ''', user_id, stage)

async def get_khamenei_attack_stage(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_attack_stage FROM users WHERE user_id = $1', user_id)
        return row['khamenei_attack_stage'] if row and row['khamenei_attack_stage'] else 'idle'

async def set_khamenei_repair_mode(user_id, mode):
    await init_db()
    if mode not in ('wait', 'instant'):
        raise ValueError('invalid repair mode')
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_repair_mode) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_repair_mode = EXCLUDED.khamenei_repair_mode
        ''', user_id, mode)

async def get_khamenei_repair_mode(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_repair_mode FROM users WHERE user_id = $1', user_id)
        mode = row['khamenei_repair_mode'] if row else None
        return mode if mode in ('wait', 'instant') else 'wait'

async def set_khamenei_attack_stage(user_id, stage):
    await init_db()
    allowed = {'idle', 'waiting_global', 'waiting_search', 'waiting_start', 'waiting_layout_choice', 'waiting_layout_name', 'waiting_buy_ammo', 'waiting_confirm', 'waiting_repair', 'repair_pending', 'done'}
    if stage not in allowed:
        raise ValueError('invalid attack stage')
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_attack_stage) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_attack_stage = EXCLUDED.khamenei_attack_stage
        ''', user_id, stage)

async def get_khamenei_attack_stage(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_attack_stage FROM users WHERE user_id = $1', user_id)
        return row['khamenei_attack_stage'] if row and row['khamenei_attack_stage'] else 'idle'

async def set_khamenei_repair_mode(user_id, mode):
    await init_db()
    if mode not in ('wait', 'instant'):
        raise ValueError('invalid repair mode')
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_repair_mode) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_repair_mode = EXCLUDED.khamenei_repair_mode
        ''', user_id, mode)

async def get_khamenei_repair_mode(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_repair_mode FROM users WHERE user_id = $1', user_id)
        mode = row['khamenei_repair_mode'] if row else None
        return mode if mode in ('wait', 'instant') else 'wait'

async def set_khamenei_limit(user_id, limit):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_limit) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_limit = EXCLUDED.khamenei_limit
        ''', user_id, int(limit))

async def get_khamenei_limit(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_limit FROM users WHERE user_id = $1', user_id)
        return int(row['khamenei_limit']) if row and row['khamenei_limit'] else 0

async def set_khamenei_scan_state(user_id, state):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_scan_state) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_scan_state = EXCLUDED.khamenei_scan_state
        ''', user_id, state)

async def get_khamenei_scan_state(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_scan_state FROM users WHERE user_id = $1', user_id)
        return row['khamenei_scan_state'] if row else None

async def set_khamenei_layouts_list(user_id, json_str):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_layouts_list) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_layouts_list = EXCLUDED.khamenei_layouts_list
        ''', user_id, json_str)

async def get_khamenei_layouts_list(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_layouts_list FROM users WHERE user_id = $1', user_id)
        if row and row['khamenei_layouts_list']:
            import json as _json
            try:
                return _json.loads(row['khamenei_layouts_list'])
            except Exception:
                return []
        return []

async def set_panel_chat_id(user_id, chat_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, panel_chat_id) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET panel_chat_id = EXCLUDED.panel_chat_id
        ''', user_id, chat_id)

async def get_panel_chat_id(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT panel_chat_id FROM users WHERE user_id = $1', user_id)
        return int(row['panel_chat_id']) if row and row['panel_chat_id'] else None


async def set_khamenei_limit_prompt(user_id, val):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO users (user_id, khamenei_limit_prompt) VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET khamenei_limit_prompt = EXCLUDED.khamenei_limit_prompt
        ''', user_id, val)

async def get_khamenei_limit_prompt(user_id):
    await init_db()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT khamenei_limit_prompt FROM users WHERE user_id = $1', user_id)
        return bool(row['khamenei_limit_prompt']) if row and row['khamenei_limit_prompt'] else False

async def add_khamenei_ally(user_id, name):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('INSERT INTO khamenei_allies (user_id, name) VALUES ($1, $2)', user_id, name)

async def get_khamenei_allies(user_id):
    await init_db()
    async with pool.acquire() as conn:
        return await conn.fetch('SELECT id, name FROM khamenei_allies WHERE user_id = $1 ORDER BY created_at DESC', user_id)

async def remove_khamenei_ally(user_id, ally_id):
    await init_db()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM khamenei_allies WHERE user_id = $1 AND id = $2', user_id, ally_id)
