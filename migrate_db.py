"""Migrate essential user data from old (blocked/quota-exceeded) Neon database
into the new database.

Usage on Render (Shell) or locally:
    OLD_DATABASE_URL="postgresql://...old..." python migrate_db.py

The script keeps the NEW database as-is (DATABASE_URL env), it only reads
from OLD_DATABASE_URL and UPSERTs each user row, preserving:
  - session_string (encrypted Telethon session; CRITICAL for selfbot to run)
  - yaqoot_balance, is_active, last_deduction
  - all ocean / tabchi / fishing / meow / personalization flags

It does NOT delete any data already present in the new DB.
"""
import asyncio
import os
import sys

import asyncpg


# Columns that make sense to migrate. If a column doesn't exist on the old
# table, it will simply be skipped.
MIGRATE_COLUMNS = [
    "username", "first_name", "phone_number",
    "session_string", "is_active", "yaqoot_balance", "last_deduction",
    "meow_chat_id", "meow_chat_title", "meow_active", "meow_interval",
    "fishing_active", "fishing_interval",
    "save_cat_active", "save_cat_announce", "save_cat_scanning",
    "calc_on", "trans_on", "g_deleted", "g_selfdestruct", "g_edited",
    "secretary_on", "secretary_text", "lock_pv",
    "always_online", "always_typing", "auto_seen", "muted_users",
    "panel_chat_id", "panel_thumb_template", "panel_thumb_circle",
    "tabchi_active", "tabchi_text", "tabchi_interval",
    "tabchi_target", "tabchi_target_title", "tabchi_targets",
    # NOTE: tabchi_banner_* columns were moved to local_store — removed from migration list
        # "tabchi_banner_b64", "tabchi_banner_kind",
    "tabchi_banner_name", "tabchi_banner_text",
    "ocean_active", "ocean_enabled", "ocean_target_chat_id", "ocean_target_chat_title",
]


async def table_exists(conn, name: str) -> bool:
    return bool(await conn.fetchval(
        "SELECT 1 FROM information_schema.tables WHERE table_name = $1", name
    ))


async def get_columns(conn, table: str) -> set[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name = $1", table
    )
    return {r["column_name"] for r in rows}


async def migrate_users(old_url: str, new_url: str) -> int:
    print(f"[MIGRATE] connecting to old DB...")
    old = await asyncpg.connect(old_url, statement_cache_size=0, command_timeout=30)
    print(f"[MIGRATE] connecting to new DB...")
    new = await asyncpg.connect(new_url, statement_cache_size=0, command_timeout=30)

    try:
        old_cols = await get_columns(old, "users")
        new_cols = await get_columns(new, "users")
        usable = [c for c in MIGRATE_COLUMNS if c in old_cols and c in new_cols]
        missing = [c for c in MIGRATE_COLUMNS if c not in (old_cols & new_cols)]
        if missing:
            print(f"[MIGRATE] skipping columns not present on both sides: {missing}")
        if not usable:
            print("[MIGRATE] nothing to migrate")
            return 0

        rows = await old.fetch(f"SELECT user_id, {', '.join(usable)} FROM users")
        print(f"[MIGRATE] found {len(rows)} user(s) in old DB")

        upsert_sql = (
            f"INSERT INTO users (user_id, {', '.join(usable)}) "
            f"VALUES ($1, {', '.join(f'${i+2}' for i in range(len(usable)))}) "
            f"ON CONFLICT (user_id) DO UPDATE SET "
            + ", ".join(f"{c} = EXCLUDED.{c}" for c in usable)
        )

        count = 0
        for row in rows:
            values = [row[c] for c in usable]
            try:
                await new.execute(upsert_sql, row["user_id"], *values)
                count += 1
            except Exception as e:
                print(f"[MIGRATE] failed for user {row['user_id']}: {type(e).__name__}: {e}")

        # Also migrate the global panel template if present
        try:
            if await table_exists(old, "global_settings") and await table_exists(new, "global_settings"):
                gs = await old.fetch("SELECT key, value FROM global_settings")
                for r in gs:
                    await new.execute(
                        "INSERT INTO global_settings (key, value) VALUES ($1, $2) "
                        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                        r["key"], r["value"],
                    )
                print(f"[MIGRATE] copied {len(gs)} global setting(s) (includes panel template)")
        except Exception as e:
            print(f"[MIGRATE] global_settings skipped: {e}")

        # Also migrate curses / enemies if they exist
        for tbl in ("curses", "enemies"):
            try:
                if not (await table_exists(old, tbl) and await table_exists(new, tbl)):
                    continue
                cols = await get_columns(old, tbl)
                col_list = [c for c in cols if c in (await get_columns(new, tbl))]
                if not col_list:
                    continue
                data = await old.fetch(f"SELECT {', '.join(col_list)} FROM {tbl}")
                for r in data:
                    try:
                        await new.execute(
                            f"INSERT INTO {tbl} ({', '.join(col_list)}) VALUES "
                            f"({', '.join(f'${i+1}' for i in range(len(col_list)))}) "
                            f"ON CONFLICT DO NOTHING",
                            *[r[c] for c in col_list],
                        )
                    except Exception:
                        pass
                print(f"[MIGRATE] copied {len(data)} row(s) from {tbl}")
            except Exception as e:
                print(f"[MIGRATE] {tbl} skipped: {e}")

        return count
    finally:
        await old.close()
        await new.close()


async def main():
    old_url = os.getenv("OLD_DATABASE_URL", "").strip()
    new_url = os.getenv("DATABASE_URL", "").strip()
    if not old_url:
        print("❌ OLD_DATABASE_URL is not set. Export it before running:")
        print('   export OLD_DATABASE_URL="postgresql://...old-neon..."')
        sys.exit(1)
    if not new_url:
        print("❌ DATABASE_URL is not set (this should be your NEW database).")
        sys.exit(1)
    if old_url == new_url:
        print("❌ OLD_DATABASE_URL and DATABASE_URL are identical. Nothing to do.")
        sys.exit(1)

    try:
        n = await migrate_users(old_url, new_url)
        print(f"\n✅ Migration finished. {n} user row(s) written to the new DB.")
        print("   Selfbots will re-launch automatically within a few seconds.")
    except Exception as e:
        print(f"\n❌ Migration failed: {type(e).__name__}: {e}")
        if "quota" in str(e).lower() or "InsufficientResources" in str(type(e)):
            print("\n👉 The OLD Neon project is still quota-blocked.")
            print("   Options:")
            print("   a) Wait until the quota resets (1st of next month).")
            print("   b) Temporarily upgrade the OLD Neon project to Launch, run this script once, then downgrade.")
        sys.exit(2)


if __name__ == "__main__":
    asyncio.run(main())
