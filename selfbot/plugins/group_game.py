"""Group Quiz Game — multiplayer online quiz playable in any Telegram group.

Commands (prefix from config, default '.'):
  .بازی شروع       → start a quiz in the current chat
  .بازی توقف       → stop the current game
  .بازی امتیازات   → show the leaderboard

How to play:
  - After .بازی شروع, the bot posts a question in the group.
  - Anyone who sends the correct answer first gets a point.
  - The game runs for 5 rounds (30s per question max).
  - At the end, the winner (highest points) is announced.

No external API needed — built-in question bank.
"""
import asyncio
import logging
import random
import re
import time

from telethon import events

from selfbot.config import config

log = logging.getLogger("selfbot.group_game")
SIG = "🎮 Jesus Self | بازی گروهی"

# ── Built-in question bank (Persian) ──────────────────────────────────
# Each item: (question, [accepted answers — first is canonical])
_QUESTIONS = [
    ("پایتخت ایران کدام شهر است؟", ["تهران", "tehran"]),
    ("بزرگ‌ترین اقیانوس جهان کدام است؟", ["اقیانوس آرام", "آرام", "pacific"]),
    ("سیارهٔ سرخ در منظومهٔ شمسی کدام است؟", ["مریخ", "mars"]),
    ("چه کسی قانون جاذبه را کشف کرد؟", ["نیوتن", "اسحاق نیوتن", "newton", "isaac newton"]),
    ("پایتخت ژاپن کدام شهر است؟", ["توکیو", "tokyo"]),
    ("طولانی‌ترین رودخانهٔ جهان کدام است؟", ["نیل", "نیل آبی", "nile"]),
    ("مولکول آب از چه عناصری تشکیل شده؟", ["هیدروژن و اکسیژن", "h2o", "اکسیژن و هیدروژن"]),
    ("نویسندهٔ کتاب شاهنامه کیست؟", ["فردوسی", "ferdowsi"]),
    ("کشور برزیل در کدام قاره قرار دارد؟", ["آمریکای جنوبی", "آمریکای جنوبی", "south america"]),
    ("پایتخت فرانسه کدام شهر است؟", ["پاریس", "paris"]),
    ("بزرگ‌ترین دریاچهٔ جهان کدام است؟", ["دریای خزر", "خزر", "caspian"]),
    ("چه حیوانی به پادشاه جنگل معروف است؟", ["شیر", "lion"]),
    ("نزدیک‌ترین سیاره به خورشید کدام است؟", ["عطارد", "mercury"]),
    ("زبان رسمی کشور آلمان چیست؟", ["آلمانی", "german"]),
    ("کدام گاز را گیاهان برای فتوسنتز جذب می‌کنند؟", ["دی‌اکسید کربن", "co2", "کربن دی‌اکسید"]),
    ("پایتخت ایتالیا کدام شهر است؟", ["رم", "rome"]),
    ("بلندترین قلهٔ جهان کدام است؟", ["اورست", "everest"]),
    ("پایتخت ترکیه کدام شهر است؟", ["آنکارا", "ankara"]),
    ("چه کسی تلفن را اختراع کرد؟", ["گراهام بل", "الکساندر گراهام بل", "bell"]),
    ("کدام کشور بیشترین جمعیت جهان را دارد؟", ["هند", "india"]),
    ("پایتخت کانادا کدام شهر است؟", ["اتاوا", "ottawa"]),
    ("رنگ حاصل از ترکیب آبی و زرد چیست؟", ["سبز", "green"]),
    ("بزرگ‌ترین صحرای جهان کدام است؟", ["صحرای صحرا", "صحرا", "sahara"]),
    ("چه کسی نقاشی مونالیزا را کشید؟", ["لئوناردو داوینچی", "داوینچی", "leonardo da vinci", "leonardo"]),
    ("پایتخت روسیه کدام شهر است؟", ["مسکو", "moscow"]),
    ("کدام عضو بدن انسان پمپاژ خون را انجام می‌دهد؟", ["قلب", "heart"]),
    ("پایتخت چین کدام شهر است؟", ["پکن", "beijing"]),
    ("چه‌کسی اولین قدم را روی ماه گذاشت؟", ["نیل آرمسترانگ", "آرمسترانگ", "neil armstrong"]),
    ("پایتخت اسپانیا کدام شهر است؟", ["مادرید", "madrid"]),
    ("کدام فلز از همه گران‌تر است؟", ["طلا", "gold"]),
    ("بزرگ‌ترین جانور روی زمین کدام است؟", ["نهنگ آبی", "نهنگ", "blue whale"]),
    ("پایتخت استرالیا کدام شهر است؟", ["کانبرا", "canberra"]),
]

# ── Game state ────────────────────────────────────────────────────────
# chat_id -> {"active": bool, "round": int, "total": int,
#             "scores": {uid: (name, score)}, "question": (q, answers),
#             "answered": bool, "task": asyncio.Task|None}
_GAMES = {}
_GAME_ROUNDS = 5
_GAME_TIME = 30  # seconds per question


def _norm(s: str) -> str:
    s = (s or "").strip().lower()
    s = s.replace("ي", "ی").replace("ك", "ک")
    s = re.sub(r"[\s\u200c]+=", "", s)
    s = re.sub(r"[\s\u200c]+", " ", s).strip()
    return s


def _check_answer(text: str, answers: list) -> bool:
    t = _norm(text)
    for a in answers:
        if t == _norm(a) or _norm(a) in t:
            return True
    return False


def _fmt_scores(g: dict) -> str:
    scores = g.get("scores") or {}
    if not scores:
        return "هیچ‌کس هنوز امتیازی نگرفته."
    rows = sorted(scores.items(), key=lambda kv: -kv[1][1])
    lines = []
    medals = ["🥇", "🥈", "🥉"]
    for i, (uid, (name, sc)) in enumerate(rows[:10]):
        m = medals[i] if i < 3 else f"{i+1}."
        lines.append(f"{m} {name} — <b>{sc}</b> امتیاز")
    return "\n".join(lines)


async def _ask_question(client, chat_id, g):
    q, answers = g["question"]
    g["answered"] = False
    await client.send_message(
        chat_id,
        f"❓ <b>سوال {g['round']} از {g['total']}:</b>\n\n{q}\n\n⏱ {_GAME_TIME} ثانیه وقت دارید — اولین جواب درست امتیاز می‌گیرد!",
        parse_mode="html",
    )


async def _game_loop(client, chat_id, g):
    try:
        for r in range(1, g["total"] + 1):
            g["round"] = r
            g["question"] = random.choice(_QUESTIONS)
            await _ask_question(client, chat_id, g)
            # Wait up to _GAME_TIME for an answer
            t0 = time.time()
            while time.time() - t0 < _GAME_TIME:
                if g["answered"]:
                    break
                await asyncio.sleep(0.5)
            if not g["answered"]:
                q, answers = g["question"]
                await client.send_message(
                    chat_id,
                    f"⏰ زمان تمام شد! جواب درست: <b>{answers[0]}</b>",
                    parse_mode="html",
                )
            await asyncio.sleep(1.5)
        # End of game
        g["active"] = False
        scores = g.get("scores") or {}
        if scores:
            top = max(scores.items(), key=lambda kv: kv[1][1])
            winner = top[1][0]
            winner_score = top[1][1]
        else:
            winner = None
            winner_score = 0
        text = f"🏁 <b>بازی تمام شد!</b>\n\n📊 <b>جدول امتیازات:</b>\n{_fmt_scores(g)}"
        if winner:
            text += f"\n\n🏆 برنده: <b>{winner}</b> با {winner_score} امتیاز!"
        text += f"\n\n<i>{SIG}</i>"
        await client.send_message(chat_id, text, parse_mode="html")
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.exception(f"[group_game] loop error: {e}")
    finally:
        # Clean up game after a short delay (keep scores briefly for /امتیازات)
        pass


def register(client) -> None:
    p = config.PREFIX or "."
    ep = re.escape(p)

    @client.on(events.NewMessage(pattern=rf"^{ep}بازی\s+شروع$"))
    async def cmd_start(event):
        chat_id = event.chat_id
        g = _GAMES.get(chat_id)
        if g and g.get("active"):
            await event.reply("⚠️ یک بازی در این چت در حال اجراست. با <code>.بازی توقف</code> متوقفش کن.", parse_mode="html")
            return
        g = {
            "active": True,
            "round": 0,
            "total": _GAME_ROUNDS,
            "scores": {},
            "question": ("", []),
            "answered": False,
            "task": None,
        }
        _GAMES[chat_id] = g
        await event.reply(
            f"🎮 <b>بازی شروع شد!</b>\n\n{_GAME_ROUNDS} سوال — اولین کسی که جواب درست بده امتیاز می‌گیره.\nبرای توقف: <code>.بازی توقف</code>\n\n<i>{SIG}</i>",
            parse_mode="html",
        )
        g["task"] = asyncio.create_task(_game_loop(client, chat_id, g))

    @client.on(events.NewMessage(pattern=rf"^{ep}بازی\s+توقف$"))
    async def cmd_stop(event):
        chat_id = event.chat_id
        g = _GAMES.get(chat_id)
        if not g or not g.get("active"):
            await event.reply("⚠️ بازی فعالی در این چت وجود ندارد.")
            return
        g["active"] = False
        try:
            if g.get("task"):
                g["task"].cancel()
        except Exception:
            pass
        await event.reply("⏹ بازی متوقف شد.")

    @client.on(events.NewMessage(pattern=rf"^{ep}بازی\s+امتیازات$"))
    async def cmd_scores(event):
        chat_id = event.chat_id
        g = _GAMES.get(chat_id)
        if not g:
            await event.reply("⚠️ بازی‌ای در این چت ثبت نشده.")
            return
        await event.reply(
            f"📊 <b>جدول امتیازات:</b>\n{_fmt_scores(g)}\n\n<i>{SIG}</i>",
            parse_mode="html",
        )

    @client.on(events.NewMessage())
    async def on_message(event):
        """Capture answers from anyone in an active game chat."""
        try:
            chat_id = event.chat_id
            g = _GAMES.get(chat_id)
            if not g or not g.get("active") or g.get("answered"):
                return
            text = (event.raw_text or "").strip()
            if not text or text.startswith(p):
                return
            q, answers = g["question"]
            if not answers:
                return
            if _check_answer(text, answers):
                g["answered"] = True
                uid = event.sender_id
                sender = await event.get_sender()
                name = getattr(sender, "first_name", None) or getattr(sender, "username", None) or "کاربر"
                cur = g["scores"].get(uid, (name, 0))
                g["scores"][uid] = (cur[0], cur[1] + 1)
                await event.reply(
                    f"✅ <b>درست بود!</b> {name} یک امتیاز گرفت.\n\n📊 امتیاز فعلی: <b>{cur[1] + 1}</b>",
                    parse_mode="html",
                )
        except Exception as e:
            log.debug(f"[group_game] on_message error: {e}")
