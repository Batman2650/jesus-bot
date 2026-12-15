"""Shared fast-throw engine for Telegram dice-style cheats.

Key speedup: the dice value is decided server-side when the message is sent,
so the returned Message already carries ``media.dice.value``. We read it
immediately instead of waiting ~4s for the animation, and we fire several
throws concurrently. FloodWait is always respected to avoid bans.
"""
import asyncio
import logging

from telethon.errors import FloodWaitError
from telethon.tl.types import InputMediaDice

log = logging.getLogger("selfbot.cheat")


def _value_of(msg):
    if msg is None:
        return None
    d = getattr(msg, "dice", None)
    if d is not None:
        v = getattr(d, "value", None)
        if v:
            return v
    media = getattr(msg, "media", None)
    d = getattr(media, "dice", None) if media is not None else None
    if d is not None:
        v = getattr(d, "value", None)
        if v:
            return v
    return None


async def _poll_value(client, chat_id, msg_id, tries=20, delay=0.2):
    """Fallback poll in case the value is not present in the send response."""
    for _ in range(tries):
        try:
            fresh = await client.get_messages(chat_id, ids=msg_id)
        except FloodWaitError as fw:
            await asyncio.sleep(getattr(fw, "seconds", 2) or 2)
            continue
        except Exception:
            fresh = None
        v = _value_of(fresh) if fresh is not None else None
        if v:
            return v
        await asyncio.sleep(delay)
    return None


async def _delete_ids(client, chat_id, ids):
    if not ids:
        return
    try:
        await client.delete_messages(chat_id, ids)
    except FloodWaitError as fw:
        await asyncio.sleep(getattr(fw, "seconds", 3) or 3)
        try:
            await client.delete_messages(chat_id, ids)
        except Exception:
            pass
    except Exception as exc:  # noqa: BLE001
        log.debug("delete batch failed: %s", exc)


async def throw_fast(client, chat_id, emoji, min_acceptable=None, exact=None,
                     batch_size=8, max_rounds=1):
    """FAST batch dice-throw engine (speed-first).

    - Fires `batch_size` throws in parallel per round.
    - Reads the value from the SEND RESPONSE (server-decided, instant) —
      no polling, no animation wait.
    - Winner = `exact` value if `exact` is set, else any value >= `min_acceptable`.
    - If a winner appears in a round: keep it, delete all other throws, return.
    - If no winner after `max_rounds` rounds: keep the highest value thrown
      (so the user still sees a real, decent roll — not an empty chat).

    Typical cost: 1 round-trip (≈200-400ms). Worst case: 2.

    Returns (success: bool, kept_value: int|None).
    """
    pending_delete = []
    best_val = None
    best_msg = None

    def _is_win(v):
        if v is None:
            return False
        if exact is not None:
            return v == exact
        if min_acceptable is not None:
            return v >= min_acceptable
        return True

    for _round in range(max_rounds):
        sends = [
            client.send_message(chat_id, file=InputMediaDice(emoji))
            for _ in range(batch_size)
        ]
        results = await asyncio.gather(*sends, return_exceptions=True)

        msgs = []
        for r in results:
            if isinstance(r, FloodWaitError):
                wait = getattr(r, "seconds", 5) or 5
                log.warning("FloodWait %ss during fast-cheat; sleeping", wait)
                await asyncio.sleep(wait)
            elif isinstance(r, Exception):
                log.warning("fast-cheat send error: %s", r)
            elif r is not None:
                msgs.append(r)

        # Read all values from response (instant).
        vals = []
        for m in msgs:
            v = _value_of(m)
            if v is None:
                v = await _poll_value(client, chat_id, m.id, tries=3, delay=0.05)
            if v is not None:
                vals.append((v, m))

        # Winner in this round?
        winner = None
        for v, m in vals:
            if _is_win(v) and (winner is None or v > winner[0]):
                winner = (v, m)
        if winner is not None:
            for v, m in vals:
                if m.id != winner[1].id:
                    pending_delete.append(m.id)
            if best_msg is not None and best_msg.id != winner[1].id:
                pending_delete.append(best_msg.id)
            if pending_delete:
                await _delete_ids(client, chat_id, pending_delete)
            return True, winner[0]

        # No winner — track best of this round vs previous best.
        for v, m in vals:
            if best_val is None or v > best_val:
                if best_msg is not None:
                    pending_delete.append(best_msg.id)
                best_val = v
                best_msg = m
            else:
                pending_delete.append(m.id)
        if pending_delete:
            await _delete_ids(client, chat_id, pending_delete)
            pending_delete = []

    return False, best_val


async def throw_until(client, chat_id, emoji, target, max_tries=400, concurrency=4, cleanup_batch=25):
    """Throw ``emoji`` until ``target`` value appears. Returns True on success."""
    attempts = 0
    pending_delete = []
    while attempts < max_tries:
        size = min(concurrency, max_tries - attempts)
        sends = [client.send_message(chat_id, file=InputMediaDice(emoji)) for _ in range(size)]
        results = await asyncio.gather(*sends, return_exceptions=True)
        msgs = []
        for r in results:
            if isinstance(r, FloodWaitError):
                wait = getattr(r, "seconds", 5) or 5
                log.warning("FloodWait %ss during cheat; sleeping", wait)
                await asyncio.sleep(wait)
            elif isinstance(r, Exception):
                log.warning("cheat send error: %s", r)
            elif r is not None:
                msgs.append(r)
        attempts += size

        winner = None
        for m in msgs:
            v = _value_of(m)
            if v is None:
                v = await _poll_value(client, chat_id, m.id)
            if v == target and winner is None:
                winner = m
            else:
                pending_delete.append(m.id)

        if winner is not None:
            if pending_delete:
                await _delete_ids(client, chat_id, pending_delete)
            return True

        if len(pending_delete) >= cleanup_batch:
            await _delete_ids(client, chat_id, pending_delete)
            pending_delete = []

        await asyncio.sleep(0.05)

    if pending_delete:
        await _delete_ids(client, chat_id, pending_delete)
    return False
