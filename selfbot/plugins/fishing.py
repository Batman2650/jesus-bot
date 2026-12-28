"""Fishing plugin: Automatically sends 'ماهی' in the target chat."""
import asyncio
import re
import time
from telethon import events
from selfbot.config import config

FISHING_TASKS = {}  # key = (user_id, chat_id) -> asyncio.Task


def _fish_key(uid, chat_id):
    return (int(uid), int(chat_id))


def _parse_cooldown(interval_str):
    try:
        parts = str(interval_str or "").strip().split(':')
        if len(parts) == 2:
            c = (int(parts[0]) * 60) + int(parts[1])
        elif len(parts) == 1:
            c = int(parts[0])
        else:
            return None
        return c if c > 0 else None
    except Exception:
        return None


async def fishing_loop_wrapper(client, chat_id, interval_str, user_id=None, immediate=False):
    cooldown = _parse_cooldown(interval_str)
    if not cooldown:
        return
    owner_id = user_id
    if owner_id is None:
        try:
            me = await client.get_me()
            owner_id = me.id
        except Exception:
            owner_id = None

    # ── Restore the persisted WALL-CLOCK schedule ──
    # The next send time lives in DB so that a restart / task recreation never
    # pushes the schedule forward by another full interval (the bug that made
    # fishing «never» fire after the first run).
    next_ts = time.time() + cooldown
    try:
        from bot.database import get_fishing_next_ts
        persisted = await get_fishing_next_ts(owner_id)
        if persisted and persisted > 0:
            # Accept the persisted time if it is within a sane window; if it is
            # far in the past (bot was off for hours) fire immediately.
            next_ts = persisted
    except Exception:
        pass
    if immediate:
        next_ts = time.time()
    _off_streak = 0
    try:
        while True:
            try:
                try:
                    from bot.anti_rip import is_quiet as _is_q
                    if owner_id and _is_q(owner_id):
                        await asyncio.sleep(15)
                        continue
                except Exception:
                    pass
                if owner_id is None:
                    me = await client.get_me()
                    owner_id = me.id
                # ── Active check inside the loop: if the user toggled off
                # externally (via DB), stop. Only exit after 3 consecutive
                # False reads so a transient DB hiccup never kills the loop.
                try:
                    from bot.database import get_fishing_active
                    if await get_fishing_active(owner_id):
                        _off_streak = 0
                    else:
                        _off_streak += 1
                        if _off_streak >= 3:
                            print(f"[FISH] active flag is off; exiting loop for uid={owner_id}")
                            return
                except Exception:
                    pass
                # ── Re-read the user's latest interval on every tick
                try:
                    from bot.database import get_fishing_interval as _gfi
                    _iv = await _gfi(owner_id)
                    _cool = _parse_cooldown(_iv)
                    if _cool and _cool != cooldown:
                        print(f"[FISH] interval changed {cooldown}s -> {_cool}s")
                        cooldown = _cool
                        next_ts = time.time() + cooldown
                        try:
                            from bot.database import set_fishing_next_ts
                            await set_fishing_next_ts(owner_id, next_ts)
                        except Exception:
                            pass
                except Exception:
                    pass
                # ── Wait until the scheduled wall-clock time.
                # Sleep in SHORT chunks (max 10s) and re-check the DB on every
                # chunk. A single long sleep was fragile: if the interval was
                # changed or the task was recreated mid-sleep, the timer could
                # be lost and fishing would never fire again.
                _abort = False
                while True:
                    delay = next_ts - time.time()
                    if delay <= 0:
                        break
                    await asyncio.sleep(min(delay, 10.0))
                    # Re-check active flag + interval so live changes apply at once.
                    try:
                        from bot.database import get_fishing_active as _gfa
                        if not await _gfa(owner_id):
                            _abort = True
                            break
                    except Exception:
                        pass
                    try:
                        from bot.database import get_fishing_interval as _gfi2
                        _cool2 = _parse_cooldown(await _gfi2(owner_id))
                        if _cool2 and _cool2 != cooldown:
                            cooldown = _cool2
                            next_ts = time.time() + cooldown
                            try:
                                from bot.database import set_fishing_next_ts as _sfn
                                await _sfn(owner_id, next_ts)
                            except Exception:
                                pass
                    except Exception:
                        pass
                if _abort:
                    print(f"[FISH] stopped mid-wait (inactive) uid={owner_id}")
                    return
                # Wait for connection (bounded). We do NOT move the schedule:
                # if we reconnect late we simply send immediately.
                _wait = 0
                while not client.is_connected() and _wait < 60:
                    await asyncio.sleep(2)
                    _wait += 2
                if not client.is_connected():
                    await asyncio.sleep(10)
                    continue
                for _try in range(3):
                    try:
                        await client.send_message(chat_id, "ماهی")
                        print(f"[FISH] sent ماهی to {chat_id}")
                        break
                    except Exception as exc:
                        print(f"[FISH] send error (try {_try + 1}/3): {exc}")
                        await asyncio.sleep(1.5)
                # ── Advance by exactly one interval, then persist it.
                next_ts += cooldown
                if next_ts <= time.time():
                    # We were late (long disconnect, slow send, ...): realign
                    # to avoid a burst of back-to-back sends.
                    next_ts = time.time() + cooldown
                try:
                    from bot.database import set_fishing_next_ts
                    await set_fishing_next_ts(owner_id, next_ts)
                except Exception:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[FISH ERROR] {exc}")
                await asyncio.sleep(2)
                next_ts = time.time() + cooldown
    except asyncio.CancelledError:
        print(f"[FISH] cancelled for uid={user_id} chat={chat_id}")
        raise

async def _fishing_watchdog(client):
    """DB-driven safety net.

    Every 20s it looks at every user with `fishing_active=1` and makes sure a
    LIVE fishing task exists for them. If the task was cancelled (client
    reconnect, manager cleanup, exception) it is re-created here — and because
    the schedule lives in DB (`fishing_next_ts`), an overdue send fires at once
    instead of waiting another full interval.
    """
    try:
        me = await client.get_me()
        uid = int(me.id)
    except Exception:
        uid = None
    if uid is None:
        return
    while True:
        try:
            if client.is_connected():
                from bot.database import (
                    get_fishing_active, get_fishing_interval,
                    get_meow_target_db,
                )
                if await get_fishing_active(uid):
                    interval = await get_fishing_interval(uid)
                    target = await get_meow_target_db(uid)
                    if interval and target and target.get("chat_id"):
                        chat_id = int(target["chat_id"])
                        key = _fish_key(uid, chat_id)
                        t = FISHING_TASKS.get(key)
                        if t is None or t.done():
                            print(f"[FISH] watchdog: (re)creating task for uid={uid} chat={chat_id}")
                            FISHING_TASKS[key] = asyncio.create_task(
                                fishing_loop_wrapper(client, chat_id, interval, uid, immediate=False)
                            )
        except Exception as exc:
            print(f"[FISH] watchdog error: {type(exc).__name__}: {exc}")
        await asyncio.sleep(20)


def register(client) -> None:
    p = config.PREFIX

    # Process both new and edited catch messages. Meowie may attach its keyboard
    # only after editing the original result message.
    _me_cache = {"id": None}
    _fish_inflight = set()
    _fish_clicked = set()

    async def _own():
        if _me_cache["id"] is None:
            try:
                me = await client.get_me()
                _me_cache["id"] = me.id
            except Exception as exc:
                print(f"[FISH] cannot identify account: {type(exc).__name__}: {exc}")
        return _me_cache["id"]

    async def _process_catch(event):
        try:
            text = event.raw_text or ""
            if not text and not getattr(event.message, "reply_markup", None):
                return

            # NEVER treat a fridge LIST page as a fishing catch. Meowie's fridge
            # LIST header is «❄️ یخچال میویی ...». The DETAIL page (after clicking a
            # fish) starts with the fish name followed by «|» and contains
            # «ارزش غذایی» — a NORMAL catch message NEVER has either «یخچال» nor
            # «ارزش غذایی».
            #
            # IMPORTANT: do NOT filter on generic fields like «سطح :», «وزن :»,
            # or «(خام» — a normal catch message ALSO shows these, so filtering
            # on them would block every legitimate fish click (which was the
            # regression the user reported).
            fridge_markers = (
                "یخچال میویی",
                "یخچال",
                "❄️ یخچال",
            )
            if any(marker in text for marker in fridge_markers):
                print(f"[FISH] skipping fridge page (contains marker): {text[:60]!r}")
                return

            from selfbot.plugins.fish_actions import detect_rarity, try_click_now
            rarity = detect_rarity(text)
            if not rarity:
                # A real Meowie catch ALWAYS states the rarity. Without it the
                # message is some other bot's keyboard (e.g. the management
                # bot panel) — clicking it caused random button spam.
                return
            # A real Meowie catch ALSO contains weight/level markers. This
            # stops ordinary Persian chat words like «معمولی» or «عادی»
            # from matching a rarity and making us click unrelated keyboards.
            _catch_markers = ("وزن", "سطح", "صید", "ماهی", "🎣", "🐟", "🐠", "🐡")
            if not any(mk in text for mk in _catch_markers):
                return

            uid = await _own()
            if uid is None:
                print("[FISH] account id unavailable; refusing to click")
                return
            if int(event.chat_id) == int(uid):
                return  # never touch Saved Messages

            # Never click buttons sent by the management / premium bot itself.
            try:
                import os as _os
                _mgmt_bots = {
                    (_os.getenv("PANEL_BOT_USERNAME") or "").lstrip("@").lower(),
                    (_os.getenv("PREMIUM_BOT_USERNAME") or "").lstrip("@").lower(),
                } - {""}
            except Exception:
                _mgmt_bots = set()
            try:
                sender = await event.get_sender()
            except Exception:
                sender = None
            _snd_uname = (getattr(sender, "username", None) or "").lower() if sender else ""
            if _snd_uname and _snd_uname in _mgmt_bots:
                return

            current_chat_id = int(event.chat_id)
            from bot.database import get_meow_target_db
            target = await get_meow_target_db(uid)
            target_chat_id = int(target["chat_id"]) if target and target.get("chat_id") else None

            allowed_chats = set()
            if target_chat_id:
                allowed_chats.add(target_chat_id)
            for _fk in FISHING_TASKS.keys():
                try:
                    if isinstance(_fk, tuple) and len(_fk) == 2:
                        if int(_fk[0]) == int(uid):
                            allowed_chats.add(int(_fk[1]))
                    else:
                        # Legacy int key (chat_id only): allow it for safety.
                        allowed_chats.add(int(_fk))
                except Exception:
                    pass
            # No configured target → do NOT click anything anywhere.
            if not allowed_chats:
                return
            if current_chat_id not in allowed_chats:
                curr_str = str(current_chat_id).replace("-100", "").replace("-", "")
                matched = any(str(c).replace("-100", "").replace("-", "") == curr_str for c in allowed_chats)
                if not matched:
                    print(f"[FISH] chat {current_chat_id} not in allowed {allowed_chats}; ignoring")
                    return

            # Only ever click keyboards that come from a BOT in an allowed
            # chat. Previously a non-bot message with any inline keyboard could
            # match the rarity words and trigger stray clicks on random buttons.
            if sender is None or not getattr(sender, "bot", False):
                return

            msg = event.message
            key = (current_chat_id, msg.id)
            if key in _fish_clicked or key in _fish_inflight:
                return
            _fish_inflight.add(key)
            try:
                markup = getattr(msg, "reply_markup", None)
                if not markup:
                    for _try in range(4):
                        await asyncio.sleep(0.7)
                        try:
                            refreshed = await client.get_messages(current_chat_id, ids=msg.id)
                            if refreshed:
                                msg = refreshed
                                markup = getattr(msg, "reply_markup", None)
                                if markup:
                                    break
                        except Exception as exc:
                            print(f"[FISH] message refresh failed: {type(exc).__name__}: {exc}")
                if not markup:
                    print(f"[FISH] catch result has no inline keyboard yet: chat={current_chat_id} message={msg.id}")
                    return

                print(f"[FISH] verified catch: rarity={rarity}, chat={current_chat_id}, message={msg.id}, sender={event.sender_id}")
                clicked = await try_click_now(client, current_chat_id, msg, owner_id=uid)
                if clicked:
                    _fish_clicked.add(key)
                    if len(_fish_clicked) > 2000:
                        _fish_clicked.clear()
                    print(f"[FISH] action completed once for {rarity}, message={msg.id}")
                else:
                    print(f"[FISH] no action performed; waiting for a possible message edit: {rarity}, message={msg.id}")
            finally:
                _fish_inflight.discard(key)
        except Exception as exc:
            print(f"[FISH] catch processing error: {type(exc).__name__}: {exc}")

    @client.on(events.NewMessage(incoming=True))
    async def on_new_meowie_catch(event: events.NewMessage.Event) -> None:
        await _process_catch(event)

    @client.on(events.MessageEdited(incoming=True))
    async def on_edited_meowie_catch(event: events.MessageEdited.Event) -> None:
        await _process_catch(event)

    @client.on(events.NewMessage(outgoing=True, pattern="^" + re.escape(p) + "تنظیم[\\s\u200c]+زمان[\\s\u200c]+ماهی[\\s\u200c]*گیری[\\s\u200c]+(\\d+:\\d+)[\\s\u200c]*$"))
    async def set_fishing_time(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        interval = event.pattern_match.group(1).strip()
        from bot.database import set_fishing_interval
        parts = interval.strip().split(':')
        mins = int(parts[0]); secs = int(parts[1])
        total = mins * 60 + secs
        await set_fishing_interval(me.id, interval)
        await event.edit(f"✅ زمان ماهیگیری شما روی **{interval}** (دقیقه:ثانیه) = هر **{total}** ثانیه تنظیم شد.")

    @client.on(events.NewMessage(outgoing=True, pattern="^" + re.escape(p) + "ماهی[\\s\u200c]*گیری[\\s\u200c]*(?:روشن|روشنش[\\s\u200c]*کن)[\\s\u200c]*$"))
    async def start_fishing(event: events.NewMessage.Event) -> None:
        try:
            me = await client.get_me()
            from bot.database import get_meow_target_db, get_fishing_interval, set_fishing_active
            target = await get_meow_target_db(me.id)
            interval = await get_fishing_interval(me.id)
            if not target or not target.get('chat_id'):
                await event.edit("⚠️ **خطا:** لطفاً ابتدا چت مقصد را با دستور `.تنظیم میویی` مشخص کنید.")
                return
            if not interval:
                await event.edit("⚠️ **خطا:** لطفاً ابتدا زمان ماهیگیری خود را با دستور `.تنظیم زمان ماهیگیری 4:20` (دقیقه:ثانیه) تنظیم کنید.")
                return
            chat_id = int(target['chat_id'])
            key = _fish_key(me.id, chat_id)
            if key in FISHING_TASKS and not FISHING_TASKS[key].done():
                await event.edit("⚠️ ماهیگیری در این چت از قبل روشن است.")
                return
            for k in list(FISHING_TASKS.keys()):
                try:
                    _uid = int(k[0]) if (isinstance(k, tuple) and len(k) == 2) else None
                except Exception:
                    _uid = None
                if _uid != int(me.id):
                    continue
                t = FISHING_TASKS.pop(k, None)
                if t and not t.done():
                    t.cancel()
            await event.edit(f"✅ شروع ماهیگیری در چت **{target['chat_title']}** با تایم **{interval}**...")
            await set_fishing_active(me.id, 1)
            # Persist the schedule so it survives restarts / task recreation.
            _cool_now = _parse_cooldown(interval) or 60
            try:
                from bot.database import set_fishing_next_ts
                await set_fishing_next_ts(me.id, time.time() + _cool_now)
            except Exception:
                pass
            FISHING_TASKS[key] = asyncio.create_task(fishing_loop_wrapper(client, chat_id, interval, me.id, immediate=True))
        except Exception as exc:
            print(f"[FISH] start_fishing error: {type(exc).__name__}: {exc}")
            try:
                await event.edit(f"❌ خطا در روشن کردن ماهیگیری: {type(exc).__name__}")
            except Exception:
                pass

    @client.on(events.NewMessage(outgoing=True, pattern="^" + re.escape(p) + "ماهی[\\s\u200c]*گیری[\\s\u200c]*(?:خاموش|خاموشش[\\s\u200c]*کن)[\\s\u200c]*$"))
    async def stop_fishing(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import set_fishing_active, get_meow_target_db
        _t = await get_meow_target_db(me.id)
        chat_id = int(_t["chat_id"]) if _t and _t.get("chat_id") else event.chat_id
        key = _fish_key(me.id, chat_id)
        stopped = False
        if key in FISHING_TASKS:
            t = FISHING_TASKS.pop(key, None)
            if t and not t.done():
                t.cancel()
            stopped = True
        # Also cancel any orphan tasks for this user (safety)
        for k in list(FISHING_TASKS.keys()):
            try:
                _uid = int(k[0]) if (isinstance(k, tuple) and len(k) == 2) else None
            except Exception:
                _uid = None
            if _uid == int(me.id):
                t = FISHING_TASKS.pop(k, None)
                if t and not t.done():
                    t.cancel()
                stopped = True
        await set_fishing_active(me.id, 0)
        if stopped:
            await event.edit("❌ ماهیگیری در این چت متوقف شد.")
        else:
            await event.edit("⚠️ ماهیگیری در این چت روشن نیست.")

    # ── Resume on client start: if user had fishing active, re-spawn the task ──
    async def _resume_fishing():
        for _ in range(90):
            try:
                if client.is_connected():
                    break
            except Exception:
                pass
            await asyncio.sleep(1)
        try:
            me = await client.get_me()
            from bot.database import (
                get_fishing_active, get_fishing_interval, get_meow_target_db,
            )
            if not await get_fishing_active(me.id):
                return
            interval = await get_fishing_interval(me.id)
            target = await get_meow_target_db(me.id)
            if not interval or not target or not target.get('chat_id'):
                return
            chat_id = int(target['chat_id'])
            key = _fish_key(me.id, chat_id)
            old = FISHING_TASKS.pop(key, None)
            if old and not old.done():
                try:
                    old.cancel()
                except Exception:
                    pass
            FISHING_TASKS[key] = asyncio.create_task(
                fishing_loop_wrapper(client, chat_id, interval, me.id, immediate=False)
            )
            print(f"[FISH] resumed loop for uid={me.id} chat={chat_id} interval={interval}")
        except Exception as exc:
            print(f"[FISH] resume failed: {type(exc).__name__}: {exc}")

    asyncio.create_task(_resume_fishing())
    try:
        asyncio.create_task(_fishing_watchdog(client))
    except Exception:
        print("[FISH] could not start watchdog")
