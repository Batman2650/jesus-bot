"""Recover sessions after ENCRYPTION_KEY change.

Root cause: previously `_derive_stable_key()` included DATABASE_URL in its
seed chain. When you migrated to a new Neon project, DATABASE_URL changed
silently, the derived key changed, and every stored session_string became
undecryptable — looking like "session revoked".

This script:
1. Tries to decrypt each user's session_string with the CURRENT key
2. If that fails, tries a list of LEGACY keys (each derived from a
   candidate env value)
3. On success, re-encrypts the plaintext with the CURRENT stable key
4. Prints per-user results

Usage (local machine):
    set OLD_DATABASE_URL=postgresql://old-neon-connection
    set NEW_DATABASE_URL=postgresql://new-neon-connection
    python recover_sessions.py

If a session still can't be decrypted by any candidate key, that user
must log in again via the panel (no way to recover a truly lost key).
"""
import asyncio
import base64
import hashlib
import os
import sys

import asyncpg
from cryptography.fernet import Fernet

CURRENT_URL = (os.getenv("NEW_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()
if not CURRENT_URL:
    print("ERROR: set NEW_DATABASE_URL or DATABASE_URL")
    sys.exit(1)


# ── Key derivation (must mirror bot/database.py) ──
def derive_key(seed: str) -> bytes:
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


# ── Candidate legacy keys (seeds that could have been used historically) ──
LEGACY_SEEDS = []
for env in ("OLD_DATABASE_URL", "OLD_BOT_TOKEN", "OLD_SESSION_STRING", "ENCRYPTION_KEY_SEED"):
    v = (os.getenv(env) or "").strip()
    if v:
        LEGACY_SEEDS.append(v)
# Fallback: the default seed (used when nothing was set)
if "jesus-self-default" not in LEGACY_SEEDS:
    LEGACY_SEEDS.append("jesus-self-default")


def try_decrypt(token: bytes, candidates):
    for name, key in candidates:
        try:
            fernet = Fernet(key)
            plain = fernet.decrypt(token).decode("utf-8")
            return name, plain, key
        except Exception:
            continue
    return None, None, None


async def main():
    # Current key: prefer explicit ENCRYPTION_KEY, else derive from stable seed
    current_key = None
    if os.getenv("ENCRYPTION_KEY"):
        current_key = os.getenv("ENCRYPTION_KEY").encode()
        current_name = "env:ENCRYPTION_KEY"
    else:
        seed = (os.getenv("ENCRYPTION_KEY_SEED")
                or os.getenv("BOT_TOKEN")
                or os.getenv("SESSION_STRING")
                or "jesus-self-default")
        current_key = derive_key(seed)
        current_name = f"derived:{seed[:8]}..."

    # Build candidate list: current first, then legacy keys
    candidates = [(current_name, current_key)]
    for i, seed in enumerate(LEGACY_SEEDS):
        if seed == (os.getenv("ENCRYPTION_KEY_SEED") or os.getenv("BOT_TOKEN")):
            continue  # already in current
        candidates.append((f"legacy_seed[{i}]", derive_key(seed)))

    print(f"Connecting to {CURRENT_URL.split('@')[1] if '@' in CURRENT_URL else CURRENT_URL}...")
    conn = await asyncpg.connect(CURRENT_URL, statement_cache_size=0)
    try:
        rows = await conn.fetch("SELECT user_id, session_string FROM users WHERE session_string IS NOT NULL")
        print(f"Found {len(rows)} rows with session_string")
        ok_current = 0
        ok_legacy = 0
        failed = 0
        for r in rows:
            uid = r["user_id"]
            token = r["session_string"].encode()
            name, plaintext, used_key = try_decrypt(token, candidates)
            if plaintext is None:
                print(f"  ❌ {uid}: could not decrypt with any candidate")
                failed += 1
                continue
            if name == current_name:
                print(f"  ✓ {uid}: decrypts with current key (no change needed)")
                ok_current += 1
                continue
            # Re-encrypt with current key
            new_token = Fernet(current_key).encrypt(plaintext.encode()).decode()
            await conn.execute(
                "UPDATE users SET session_string = $1, session_invalid = 0, session_invalid_reason = NULL WHERE user_id = $2",
                new_token, uid,
            )
            print(f"  🔧 {uid}: recovered via {name} → re-encrypted with current key")
            ok_legacy += 1
        print(f"\nSummary: {ok_current} already OK, {ok_legacy} recovered, {failed} failed")
        if failed:
            print("\nFor failed users, ask them to log in again via the panel.")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
