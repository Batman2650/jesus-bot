"""Copy all data from the primary DATABASE_URL to DB_FALLBACK_URL.

Use this when the current Neon project hits its quota and you want to
move to a fresh free Postgres (new Neon project, Supabase, Railway, etc.)
without losing any user data.

Usage (local machine):
    set OLD_DATABASE_URL=postgresql://old-neon-connection
    set NEW_DATABASE_URL=postgresql://new-postgres-connection
    python migrate_neon_to_fallback.py

Then in Render, set:
    DATABASE_URL      = new (or keep old)
    DB_FALLBACK_URL   = new (recommended)

This script:
1. Connects to both databases
2. Creates the full schema on the new DB (via bot.database.init_db)
3. Copies every row from every known table
4. Preserves sequences (curses.id)
5. Verifies row counts match

Safe to run multiple times — uses ON CONFLICT where possible.
"""
import asyncio
import os
import sys

import asyncpg

OLD_URL = (os.getenv("OLD_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()
NEW_URL = (os.getenv("NEW_DATABASE_URL") or os.getenv("DB_FALLBACK_URL") or "").strip()

if not OLD_URL or not NEW_URL:
    print("ERROR: set OLD_DATABASE_URL and NEW_DATABASE_URL")
    sys.exit(1)

# Known tables in order that respects foreign-key-free dependencies
TABLES = [
    "users",
    "global_settings",
    "enemies",
    "curses",
    "premium_emoji_map",
    "premium_resend",
    "secure_msgs",
]


async def main():
    print("Connecting to OLD database...")
    old = await asyncpg.connect(OLD_URL, statement_cache_size=0)
    print("Connecting to NEW database...")
    new = await asyncpg.connect(NEW_URL, statement_cache_size=0)

    # ── Step 1: build schema on NEW by pointing bot.database at it ──
    print("Creating schema on NEW database...")
    os.environ["DATABASE_URL"] = NEW_URL
    os.environ.pop("DB_FALLBACK_URL", None)
    try:
        import importlib
        import bot.database as _dbmod
        importlib.reload(_dbmod)
        await _dbmod.init_db()
        print("Schema created.")
    except Exception as e:
        print(f"WARN: init_db failed: {type(e).__name__}: {e}")

    # ── Step 2: copy each table ──
    total_rows = 0
    for tbl in TABLES:
        try:
            rows = await old.fetch(f"SELECT * FROM {tbl}")
        except Exception as e:
            print(f"[{tbl}] SKIP (old): {e}")
            continue
        if not rows:
            print(f"[{tbl}] 0 rows")
            continue
        cols = list(rows[0].keys())
        placeholders = ", ".join(f"${i+1}" for i in range(len(cols)))
        col_sql = ", ".join(cols)
        # Build a conflict clause based on the likely PK
        pk_map = {
            "users": "user_id",
            "global_settings": "key",
            "enemies": "user_id, enemy_id",
            "premium_emoji_map": "user_id, trigger",
            "premium_resend": "token",
            "secure_msgs": "token",
        }
        pk = pk_map.get(tbl)
        if pk:
            set_sql = ", ".join(f"{c}=EXCLUDED.{c}" for c in cols if c not in pk.split(", "))
            conflict = f"ON CONFLICT ({pk}) DO UPDATE SET {set_sql}" if set_sql else f"ON CONFLICT ({pk}) DO NOTHING"
        else:
            conflict = ""  # curses has SERIAL id — plain insert

        inserted = 0
        for r in rows:
            try:
                await new.execute(
                    f"INSERT INTO {tbl} ({col_sql}) VALUES ({placeholders}) {conflict}",
                    *[r[c] for c in cols],
                )
                inserted += 1
            except Exception as e:
                print(f"[{tbl}] row insert failed: {type(e).__name__}: {str(e)[:100]}")
        print(f"[{tbl}] {inserted}/{len(rows)} rows copied")
        total_rows += inserted

    # ── Step 3: fix curses sequence ──
    try:
        await new.execute(
            "SELECT setval(pg_get_serial_sequence('curses','id'), "
            "COALESCE((SELECT MAX(id) FROM curses), 1))"
        )
        print("[curses] sequence fixed")
    except Exception as e:
        print(f"[curses] sequence fix failed: {e}")

    # ── Step 4: verify ──
    print("\nVerifying counts...")
    ok = True
    for tbl in TABLES:
        try:
            c_old = await old.fetchval(f"SELECT COUNT(*) FROM {tbl}")
            c_new = await new.fetchval(f"SELECT COUNT(*) FROM {tbl}")
            mark = "✅" if c_old == c_new else "⚠️"
            print(f"  {mark} {tbl}: old={c_old} new={c_new}")
            if c_old != c_new:
                ok = False
        except Exception as e:
            print(f"  ⚠️ {tbl}: verify failed ({e})")

    await old.close()
    await new.close()
    print(f"\nTotal rows copied: {total_rows}")
    print("Migration complete." if ok else "Migration complete (with warnings).")


if __name__ == "__main__":
    asyncio.run(main())
