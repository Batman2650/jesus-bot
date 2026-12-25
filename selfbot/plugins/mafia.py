"""Mafia game (بازی مافیا) — group chat multiplayer game for the selfbot.

Start command:  /start_game_mafia
Guide command:  راهنما

Requirements: the selfbot account must be admin in the group with
at least `pin messages` and `delete messages` permissions.

Flow:
  1. Lobby: choose player count (5..10), panel is pinned, players join/leave.
  2. When full, host presses Start -> roles are assigned via DM.
  3. Night (60s): mafia kills, doctor saves, detective inspects (via DM panels).
  4. Day: each alive player speaks in turn (30s). Only the current speaker
     may talk; any other message is deleted immediately.
  5. Voting (30s): alive players vote via buttons; majority is eliminated.
  6. Win check: mafia >= citizens -> mafia wins; mafia == 0 -> citizens win.

Roles (classic Iranian mafia): mafia, doctor, detective, citizen.
Mafia count = max(1, players // 4) (2 for 8+ players).
"""
import asyncio
import logging
import random

from telethon import events
from telethon.tl.custom import Button
from telethon.tl.types import MessageActionChatAddUser, MessageActionChatJoinedByLink

log = logging.getLogger("selfbot.mafia")
SIG = "🎭 Jesus Self | مافیا"

ROLE_MAFIA = "مافیا"
ROLE_DOCTOR = "پزشک"
ROLE_DETECTIVE = "کارآگاه"
ROLE_CITIZEN = "شهروند"

_GAMES = {}  # chat_id -> game dict

NIGHT_TIME = 60
SPEAK_TIME = 30
VOTE_TIME = 30


def _alive_list(g):
    return list(g["alive"])


def _name(g, uid):
    return g["players"].get(uid, str(uid))


async def _send(client, chat_id, text, buttons=None):
    try:
        return await client.send_message(chat_id, text, buttons=buttons, parse_mode="html", link_preview=False)
    except Exception:
        try:
            return await client.send_message(chat_id, text, buttons=buttons, link_preview=False)
        except Exception:
            try:
                return await client.send_message(chat_id, text)
            except Exception as e:
                log.warning(f"[mafia] send failed: {e}")
                return None


async def _safe_delete(client, chat_id, msg_ids):
    try:
        await client.delete_messages(chat_id, msg_ids)
    except Exception:
        pass


async def _pin(client, chat_id, msg_id):
    try:
        await client.pin_message(chat_id, msg_id, notify=False)
    except Exception as e:
        log.warning(f"[mafia] pin failed (admin?): {e}")


def _lobby_text(g):
    lines = ["🎭 <b>بازی مافیا</b>", ""]
    lines.append(f"👥 تعداد بازیکنان: <b>{len(g['players'])}</b> از <b>{g['max_players']}</b>")
    lines.append("")
    if g["players"]:
        lines.append("<b>بازیکنان:</b>")
        for i, (uid, name) in enumerate(g["players"].items(), 1):
            lines.append(f"{i}. {name}")
    else:
        lines.append("هنوز کسی عضو نشده.")
    lines.append("")
    lines.append("برای عضویت یا خروج از دکمه‌های زیر استفاده کنید.")
    return "\n".join(lines)


def _lobby_buttons(g):
    rows = [
        [Button.inline("✅ عضو شدن", data="mf_join"), Button.inline("❌ خارج شدن", data="mf_leave")],
    ]
    if len(g["players"]) >= g["max_players"] and g["host_id"]:
        rows.append([Button.inline("🚀 شروع بازی", data="mf_start")])
    rows.append([Button.inline("🔄 بروزرسانی", data="mf_refresh")])
    return rows


async def _update_lobby(client, g):
    text = _lobby_text(g)
    kb = _lobby_buttons(g)
    pid = g.get("panel_id")
    chat_id = g["chat_id"]
    if pid:
        try:
            await client.edit_message(chat_id, pid, text, buttons=kb, parse_mode="html")
            return
        except Exception:
            pass
    msg = await _send(client, chat_id, text, kb)
    if msg is not None:
        g["panel_id"] = msg.id
        await _pin(client, chat_id, msg.id)


async def _dm(client, uid, text, buttons=None):
    try:
        return await client.send_message(uid, text, buttons=buttons, parse_mode="html", link_preview=False)
    except Exception as e:
        log.warning(f"[mafia] DM to {uid} failed: {e}")
        return None


async def _assign_roles(g):
    uids = list(g["players"].keys())
    random.shuffle(uids)
    n = len(uids)
    mafia_count = max(1, n // 4)
    if n >= 8:
        mafia_count = 2
    roles = {}
    for i, uid in enumerate(uids):
        if i < mafia_count:
            roles[uid] = ROLE_MAFIA
        elif i == mafia_count:
            roles[uid] = ROLE_DOCTOR
        elif i == mafia_count + 1:
            roles[uid] = ROLE_DETECTIVE
        else:
            roles[uid] = ROLE_CITIZEN
    g["roles"] = roles
    g["mafia"] = [u for u, r in roles.items() if r == ROLE_MAFIA]
    g["alive"] = set(uids)


async def _send_role_dms(client, g):
    for uid, role in g["roles"].items():
        if role == ROLE_MAFIA:
            others = [u for u in g["mafia"] if u != uid]
            extra = ""
            if others:
                extra = "\nهم‌تیمی‌های تو: " + "، ".join(_name(g, u) for u in others)
            txt = f"🔴 نقش تو: <b>مافیا</b>{extra}\n\nهر شب یک نفر را برای حذف انتخاب کن."
        elif role == ROLE_DOCTOR:
            txt = "💉 نقش تو: <b>پزشک</b>\n\nهر شب یک نفر را از مرگ نجات بده (می‌توانی خودت را هم نجات دهی)."
        elif role == ROLE_DETECTIVE:
            txt = "🔍 نقش تو: <b>کارآگاه</b>\n\nهر شب یک نفر را بازرسی کن تا بفهمی مافیا هست یا نه."
        else:
            txt = "👤 نقش تو: <b>شهروند</b>\n\nدر روز صحبت کن و با رأی‌گیری مافیا را پیدا کن."
        await _dm(client, uid, txt)


async def _night_phase(client, chat_id, g):
    g["state"] = "night"
    g["night_actions"] = {"mafia_target": None, "doctor_target": None, "detective_target": None}
    await _send(client, chat_id, "🌙 <b>شب شد.</b>\n\nهمه به پیوی بروید و از قابلیت نقش خود استفاده کنید. ۶۰ ثانیه وقت دارید.")
    alive = _alive_list(g)
    for uid in alive:
        role = g["roles"].get(uid)
        if role == ROLE_MAFIA:
            btns = [[Button.inline(_name(g, t), data=f"mf_kill:{t}")] for t in alive if t != uid]
            await _dm(client, uid, "🔴 <b>انتخاب مافیا:</b>\nچه کسی را می‌خواهی حذف کنی؟", btns)
        elif role == ROLE_DOCTOR:
            btns = [[Button.inline(_name(g, t), data=f"mf_save:{t}")] for t in alive]
            await _dm(client, uid, "💉 <b>انتخاب پزشک:</b>\nچه کسی را نجات می‌دهی؟", btns)
        elif role == ROLE_DETECTIVE:
            btns = [[Button.inline(_name(g, t), data=f"mf_check:{t}")] for t in alive if t != uid]
            await _dm(client, uid, "🔍 <b>انتخاب کارآگاه:</b>\nچه کسی را بازرسی می‌کنی؟", btns)
    g["night_task"] = asyncio.create_task(_night_timer(client, chat_id, g))


async def _night_timer(client, chat_id, g):
    try:
        await asyncio.sleep(NIGHT_TIME)
        if g.get("state") != "night":
            return
        await _resolve_night(client, chat_id, g)
    except asyncio.CancelledError:
        pass


async def _resolve_night(client, chat_id, g):
    na = g.get("night_actions") or {}
    mafia_target = na.get("mafia_target")
    doctor_target = na.get("doctor_target")
    killed = None
    if mafia_target and mafia_target != doctor_target:
        killed = mafia_target
        if killed in g["alive"]:
            g["alive"].discard(killed)
    if killed:
        await _send(client, chat_id, f"☀️ <b>صبح شد.</b>\n\n💀 {_name(g, killed)} شب گذشته کشته شد. نقش او: <b>{g['roles'].get(killed, '?')}</b>")
    else:
        await _send(client, chat_id, "☀️ <b>صبح شد.</b>\n\n🕊 شب بدون کشته‌شدن گذشت.")
    if await _check_win(client, chat_id, g):
        return
    await _day_phase(client, chat_id, g)


async def _day_phase(client, chat_id, g):
    g["state"] = "day_speak"
    alive = _alive_list(g)
    random.shuffle(alive)
    g["speaker_order"] = alive
    g["speaker_idx"] = 0
    g["night_actions"] = {}
    await _next_speaker(client, chat_id, g)


async def _next_speaker(client, chat_id, g):
    if g.get("state") != "day_speak":
        return
    idx = g.get("speaker_idx", 0)
    order = g.get("speaker_order") or []
    while idx < len(order) and order[idx] not in g["alive"]:
        idx += 1
    if idx >= len(order):
        await _start_voting(client, chat_id, g)
        return
    g["speaker_idx"] = idx
    speaker = order[idx]
    g["current_speaker"] = speaker
    await _send(
        client, chat_id,
        f"🎤 <b>نوبت {_name(g, speaker)} است.</b>\n\n⏱ {SPEAK_TIME} ثانیه وقت داری صحبت کنی (متن یا ویس)."
    )
    g["speak_task"] = asyncio.create_task(_speak_timer(client, chat_id, g, speaker, idx))


async def _speak_timer(client, chat_id, g, speaker, idx):
    try:
        await asyncio.sleep(SPEAK_TIME)
        if g.get("state") != "day_speak" or g.get("current_speaker") != speaker:
            return
        g["speaker_idx"] = idx + 1
        await _next_speaker(client, chat_id, g)
    except asyncio.CancelledError:
        pass


async def _start_voting(client, chat_id, g):
    g["state"] = "voting"
    g["votes"] = {}
    g["voted"] = set()
    alive = _alive_list(g)
    rows = [[Button.inline(_name(g, u), data=f"mf_vote:{u}")] for u in alive]
    msg = await _send(
        client, chat_id,
        f"🗳 <b>رای‌گیری شروع شد!</b>\n\n{len(alive)} بازیکن زنده. هر نفر یک رأی — {VOTE_TIME} ثانیه وقت دارید.",
        rows,
    )
    g["vote_msg_id"] = msg.id if msg is not None else None
    g["vote_task"] = asyncio.create_task(_vote_timer(client, chat_id, g))


async def _vote_timer(client, chat_id, g):
    try:
        await asyncio.sleep(VOTE_TIME)
        if g.get("state") != "voting":
            return
        await _resolve_vote(client, chat_id, g)
    except asyncio.CancelledError:
        pass


async def _resolve_vote(client, chat_id, g):
    votes = g.get("votes") or {}
    counts = {}
    for voter, target in votes.items():
        counts[target] = counts.get(target, 0) + 1
    if not counts:
        await _send(client, chat_id, "🗳 رأی‌گیری بدون رأی تمام شد.")
        await _day_phase(client, chat_id, g)
        return
    top = max(counts.values())
    top_targets = [t for t, c in counts.items() if c == top]
    if len(top_targets) > 1:
        await _send(client, chat_id, "🗳 رأی‌گیری مساوی بود — کسی حذف نشد.")
    else:
        eliminated = top_targets[0]
        if eliminated in g["alive"]:
            g["alive"].discard(eliminated)
            await _send(
                client, chat_id,
                f"🗳 <b>{_name(g, eliminated)}</b> با اکثریت آرا از بازی حذف شد.\nنقش او: <b>{g['roles'].get(eliminated, '?')}</b>"
            )
    if await _check_win(client, chat_id, g):
        return
    await _night_phase(client, chat_id, g)


async def _check_win(client, chat_id, g):
    alive = g["alive"]
    mafia_alive = [u for u in alive if g["roles"].get(u) == ROLE_MAFIA]
    citizens_alive = [u for u in alive if g["roles"].get(u) != ROLE_MAFIA]
    if not mafia_alive:
        await _send(client, chat_id, "🏁 <b>بازی تمام شد!</b>\n\n🎉 شهروندان برنده شدند! مافیاها حذف شدند.")
        g["state"] = "ended"
        _GAMES.pop(chat_id, None)
        return True
    if len(mafia_alive) >= len(citizens_alive):
        await _send(client, chat_id, "🏁 <b>بازی تمام شد!</b>\n\n🔴 مافیا برنده شد! تعداد مافیا بیشتر یا برابر شهروندان شد.")
        g["state"] = "ended"
        _GAMES.pop(chat_id, None)
        return True
    return False


async def _check_admin(client, chat_id, uid):
    try:
        perms = await client.get_permissions(chat_id, uid)
        return bool(perms.is_admin or getattr(perms, "is_creator", False))
    except Exception:
        return False


async def _check_bot_admin(client, chat_id):
    try:
        me = await client.get_me()
        perms = await client.get_permissions(chat_id, me.id)
        can_pin = bool(getattr(perms, "can_pin_messages", False) or perms.is_admin or getattr(perms, "is_creator", False))
        can_del = bool(getattr(perms, "delete_messages", False) or perms.is_admin or getattr(perms, "is_creator", False))
        return can_pin and can_del
    except Exception:
        return False


GUIDE_TEXT = (
    "🎭 <b>راهنمای بازی مافیا</b>\n\n"
    "<b>نقش‌ها:</b>\n"
    "• 🔴 <b>مافیا</b> — هر شب یک نفر را حذف می‌کند؛ هدف: نابودی شهروندان.\n"
    "• 💉 <b>پزشک</b> — هر شب یک نفر را از مرگ نجات می‌دهد.\n"
    "• 🔍 <b>کارآگاه</b> — هر شب یک نفر را بازرسی می‌کند و می‌فهمد مافیا هست یا نه.\n"
    "• 👤 <b>شهروند</b> — در روز صحبت و رأی‌گیری می‌کند.\n\n"
    "<b>روند بازی:</b>\n"
    "۱) لابی: تعداد بازیکنان (۵ تا ۱۰) انتخاب می‌شود و بقیه با دکمهٔ «عضو شدن» وارد می‌شوند.\n"
    "۲) با پر شدن ظرفیت، میزبان بازی را شروع می‌کند.\n"
    "۳) شب (۶۰ ثانیه): هر نقش در پیوی انتخاب خود را انجام می‌دهد.\n"
    "۴) روز: بازیکنان به‌ترتیب ۳۰ ثانیه صحبت می‌کنند. فقط نفر نوبت‌دار حق حرف زدن دارد و بقیه پیام‌هایشان پاک می‌شود.\n"
    "۵) رأی‌گیری (۳۰ ثانیه): هر بازیکن با کلیک روی دکمه به یک نفر رأی می‌دهد؛ بیشترین رأی حذف می‌شود.\n"
    "۶) بازی تا برنده‌شدن مافیا یا شهروندان ادامه دارد.\n\n"
    "<b>دستورات:</b>\n"
    "• <code>/start_game_mafia</code> — شروع بازی و باز کردن پنل لابی\n"
    "• <code>راهنما</code> — نمایش همین راهنما\n\n"
    "<i>⚠️ ربات سلف باید در گروه ادمین باشد و دسترسی‌های «پین کردن پیام» و «حذف پیام» را داشته باشد.</i>"
)


def register(client) -> None:
    @client.on(events.NewMessage(pattern=r"^/start_game_mafia$"))
    async def cmd_start_game(event):
        chat_id = event.chat_id
        if chat_id in _GAMES and _GAMES[chat_id].get("state") not in ("ended",):
            await event.reply("⚠️ یک بازی مافیا در این گروه در حال اجراست.")
            return
        ok_admin = await _check_bot_admin(client, chat_id)
        if not ok_admin:
            await event.reply(
                "⚠️ ربات سلف باید در این گروه ادمین باشد و دسترسی «پین کردن پیام» و «حذف پیام» داشته باشد.\n"
                "لطفاً ابتدا این دسترسی‌ها را بدهید.",
                parse_mode="html",
            )
            return
        g = {
            "chat_id": chat_id,
            "host_id": event.sender_id,
            "state": "lobby",
            "max_players": None,
            "players": {},
            "panel_id": None,
            "roles": {},
            "alive": set(),
            "mafia": [],
        }
        _GAMES[chat_id] = g
        rows = [[Button.inline(f"{n} نفر", data=f"mf_count:{n}") for n in range(5, 11)]]
        msg = await _send(
            client, chat_id,
            "🎭 <b>بازی مافیا</b>\n\nتعداد بازیکنان را انتخاب کنید (۵ تا ۱۰ نفر):\n\n"
            "<i>فقط مالک یا ادمین گروه می‌تواند تعداد را انتخاب کند.</i>",
            rows,
        )
        if msg is not None:
            g["panel_id"] = msg.id
            await _pin(client, chat_id, msg.id)

    @client.on(events.NewMessage(pattern=r"^راهنما$"))
    async def cmd_guide(event):
        await event.reply(GUIDE_TEXT, parse_mode="html", link_preview=False)

    @client.on(events.NewMessage(pattern=r"^/$"))
    async def cmd_slash(event):
        await event.reply(GUIDE_TEXT, parse_mode="html", link_preview=False)

    @client.on(events.NewMessage(pattern=r"^/help$"))
    async def cmd_help(event):
        await event.reply(GUIDE_TEXT, parse_mode="html", link_preview=False)

    @client.on(events.ChatAction())
    async def on_chat_action(event):
        """Welcome message when the selfbot is added to a group."""
        try:
            me = await client.get_me()
            added_me = False
            # user_added with our id
            if getattr(event, "user_added", False):
                if getattr(event, "user_id", None) == me.id:
                    added_me = True
            # user_joined with our id
            if getattr(event, "user_joined", False):
                if getattr(event, "user_id", None) == me.id:
                    added_me = True
            if not added_me:
                return
            chat_id = event.chat_id
            await _send(
                client, chat_id,
                "👋 <b>سلام! من جیزس هستم (سلف‌بات).</b>\n\n"
                "برای اجرای بازی مافیا و قابلیت‌های کامل، لطفاً مرا در این گروه <b>ادمین</b> کنید و حداقل این دسترسی‌ها را بدهید:\n"
                "• 📌 پین کردن پیام\n"
                "• 🗑 حذف پیام\n\n"
                "سپس با ارسال <code>/</code> یا <code>/help</code> لیست دستورات را ببینید.\n"
                "برای شروع بازی: <code>/start_game_mafia</code>\n\n"
                "<i>🎭 Jesus Self | Mafia</i>"
            )
        except Exception as e:
            log.debug(f"[mafia] chat_action error: {e}")

    @client.on(events.CallbackQuery(pattern=rb"^mf_"))
    async def on_cb(event):
        data = event.data.decode("utf-8") if isinstance(event.data, bytes) else str(event.data)
        chat_id = event.chat_id
        uid = event.sender_id
        g = _GAMES.get(chat_id)
        if not g:
            await event.answer("بازی‌ای فعال نیست.", alert=True)
            return
        try:
            if data.startswith("mf_count:"):
                if not await _check_admin(client, chat_id, uid):
                    await event.answer("فقط مالک/ادمین گروه می‌تواند تعداد را تعیین کند.", alert=True)
                    return
                n = int(data.split(":")[1])
                g["max_players"] = n
                g["host_id"] = uid
                await event.answer(f"تعداد: {n} نفر")
                await _update_lobby(client, g)
                return

            if data == "mf_join":
                if g.get("state") != "lobby" or not g.get("max_players"):
                    await event.answer("لابی باز نیست.", alert=True)
                    return
                if uid in g["players"]:
                    await event.answer("شما قبلاً عضو شده‌اید.", alert=True)
                    return
                if len(g["players"]) >= g["max_players"]:
                    await event.answer("ظرفیت پر است.", alert=True)
                    return
                try:
                    sender = await event.get_sender()
                    name = getattr(sender, "first_name", None) or getattr(sender, "username", None) or str(uid)
                except Exception:
                    name = str(uid)
                g["players"][uid] = name
                await event.answer("عضو شدید ✅")
                await _update_lobby(client, g)
                return

            if data == "mf_leave":
                if uid in g["players"]:
                    g["players"].pop(uid, None)
                    await event.answer("خارج شدید")
                    await _update_lobby(client, g)
                else:
                    await event.answer("شما عضو نیستید.", alert=True)
                return

            if data == "mf_refresh":
                await event.answer("🔄")
                await _update_lobby(client, g)
                return

            if data == "mf_start":
                if g.get("state") != "lobby":
                    await event.answer("بازی قبلاً شروع شده.", alert=True)
                    return
                if not await _check_admin(client, chat_id, uid):
                    await event.answer("فقط مالک/ادمین گروه می‌تواند بازی را شروع کند.", alert=True)
                    return
                if len(g["players"]) < g.get("max_players", 0):
                    await event.answer("هنوز بازیکنان کامل نشده‌اند.", alert=True)
                    return
                await event.answer("🚀 بازی شروع شد")
                await _assign_roles(g)
                await _send_role_dms(client, g)
                await _send(client, chat_id, "🎭 <b>بازی شروع شد!</b>\n\nنقش هر بازیکن در پیوی ارسال شد.\n🌙 شب اول شروع می‌شود...")
                await _night_phase(client, chat_id, g)
                return

            if data.startswith("mf_kill:"):
                if g.get("state") != "night":
                    await event.answer("فقط در شب.", alert=True)
                    return
                target = int(data.split(":")[1])
                g["night_actions"]["mafia_target"] = target
                await event.answer("انتخاب شد")
                return

            if data.startswith("mf_save:"):
                if g.get("state") != "night":
                    await event.answer("فقط در شب.", alert=True)
                    return
                target = int(data.split(":")[1])
                g["night_actions"]["doctor_target"] = target
                await event.answer("نجات داده شد")
                return

            if data.startswith("mf_check:"):
                if g.get("state") != "night":
                    await event.answer("فقط در شب.", alert=True)
                    return
                target = int(data.split(":")[1])
                is_mafia = g["roles"].get(target) == ROLE_MAFIA
                await event.answer("مافیا است 🔴" if is_mafia else "مافیا نیست 🟢", alert=True)
                return

            if data.startswith("mf_vote:"):
                if g.get("state") != "voting":
                    await event.answer("فقط در زمان رأی‌گیری.", alert=True)
                    return
                if uid not in g["alive"]:
                    await event.answer("شما زنده نیستید.", alert=True)
                    return
                if uid in g.get("voted", set()):
                    await event.answer("شما قبلاً رأی داده‌اید.", alert=True)
                    return
                target = int(data.split(":")[1])
                if target not in g["alive"]:
                    await event.answer("این بازیکن زنده نیست.", alert=True)
                    return
                g["voted"].add(uid)
                g["votes"][uid] = target
                await event.answer(f"رأی شما به {_name(g, target)} ثبت شد")
                return
        except Exception as e:
            log.exception(f"[mafia] cb error: {e}")
            try:
                await event.answer(f"خطا: {e}", alert=True)
            except Exception:
                pass

    @client.on(events.NewMessage())
    async def silence_non_speakers(event):
        try:
            chat_id = event.chat_id
            g = _GAMES.get(chat_id)
            if not g or g.get("state") != "day_speak":
                return
            uid = event.sender_id
            speaker = g.get("current_speaker")
            if speaker is None:
                return
            if uid != speaker:
                await _safe_delete(client, chat_id, [event.message.id])
        except Exception as e:
            log.debug(f"[mafia] silence error: {e}")
