"""Profile rotation plugin.

Two independent toggles per account:

1) Rotating Font (`.فونت چرخشی روشن` / `.فونت چرخشی خاموش`)
   Every 10 minutes, the account's first_name is replaced with a
   stylized Unicode font variant of its base name. Cycles through ~20
   font families (bold, italic, script, bubble, small-caps, etc.).

2) Clock Name (`.ساعت اسم روشن` / `.ساعت اسم خاموش`)
   Every 60 seconds, appends/updates the current Tehran local time to
   the base name — e.g. `Ali | 21:47`.

Both features persist base name in DB so toggling off restores the
original `first_name` exactly. Loops are resilient to disconnects and
rate limits; they read the toggle from DB on every tick so the panel
can toggle them live without restart.
"""
import asyncio
import datetime
import logging
import re

import pytz
from telethon import events, functions

from selfbot.config import config

log = logging.getLogger("selfbot.profile_rotation")

# ── Unicode font families ────────────────────────────────────────────
# Each entry maps a-z, A-Z, 0-9 to stylized Unicode codepoints. Only the
# families that Telegram accepts in a display name are included.
_FONTS = {
    "bold": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝐚𝐛𝐜𝐝𝐞𝐟𝐠𝐡𝐢𝐣𝐤𝐥𝐦𝐧𝐨𝐩𝐪𝐫𝐬𝐭𝐮𝐯𝐰𝐱𝐲𝐳",
        "U": "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙",
        "D": "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗",
    },
    "italic": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝑎𝑏𝑐𝑑𝑒𝑓𝑔ℎ𝑖𝑗𝑘𝑙𝑚𝑛𝑜𝑝𝑞𝑟𝑠𝑡𝑢𝑣𝑤𝑥𝑦𝑧",
        "U": "𝐴𝐵𝐶𝐷𝐸𝐹𝐺𝐻𝐼𝐽𝐾𝐿𝑀𝑁𝑂𝑃𝑄𝑅𝑆𝑇𝑈𝑉𝑊𝑋𝑌𝑍",
        "D": "0123456789",
    },
    "bold_italic": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝒂𝒃𝒄𝒅𝒆𝒇𝒈𝒉𝒊𝒋𝒌𝒍𝒎𝒏𝒐𝒑𝒒𝒓𝒔𝒕𝒖𝒗𝒘𝒙𝒚𝒛",
        "U": "𝑨𝑩𝑪𝑫𝑬𝑭𝑮𝑯𝑰𝑱𝑲𝑳𝑴𝑵𝑶𝑷𝑸𝑹𝑺𝑻𝑼𝑽𝑾𝑿𝒀𝒁",
        "D": "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗",
    },
    "script": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝒶𝒷𝒸𝒹ℯ𝒻ℊ𝒽𝒾𝒿𝓀𝓁𝓂𝓃ℴ𝓅𝓆𝓇𝓈𝓉𝓊𝓋𝓌𝓍𝓎𝓏",
        "U": "𝒜ℬ𝒞𝒟ℰℱ𝒢ℋℐ𝒥𝒦ℒℳ𝒩𝒪𝒫𝒬ℛ𝒮𝒯𝒰𝒱𝒲𝒳𝒴𝒵",
        "D": "0123456789",
    },
    "bold_script": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝓪𝓫𝓬𝓭𝓮𝓯𝓰𝓱𝓲𝓳𝓴𝓵𝓶𝓷𝓸𝓹𝓺𝓻𝓼𝓽𝓾𝓿𝔀𝔁𝔂𝔃",
        "U": "𝓐𝓑𝓒𝓓𝓔𝓕𝓖𝓗𝓘𝓙𝓚𝓛𝓜𝓝𝓞𝓟𝓠𝓡𝓢𝓣𝓤𝓥𝓦𝓧𝓨𝓩",
        "D": "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗",
    },
    "double": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝕒𝕓𝕔𝕕𝕖𝕗𝕘𝕙𝕚𝕛𝕜𝕝𝕞𝕟𝕠𝕡𝕢𝕣𝕤𝕥𝕦𝕧𝕨𝕩𝕪𝕫",
        "U": "𝔸𝔹ℂ𝔻𝔼𝔽𝔾ℍ𝕀𝕁𝕂𝕃𝕄ℕ𝕆ℙℚℝ𝕊𝕋𝕌𝕍𝕎𝕏𝕐ℤ",
        "D": "𝟘𝟙𝟚𝟛𝟜𝟝𝟞𝟟𝟠𝟡",
    },
    "mono": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣",
        "U": "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉",
        "D": "𝟶𝟷𝟸𝟹𝟺𝟻𝟼𝟽𝟾𝟿",
    },
    "bubble": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "ⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ",
        "U": "ⒶⒷⒸⒹⒺⒻⒼⒽⒾⒿⓀⓁⓂⓃⓄⓅⓆⓇⓈⓉⓊⓋⓌⓍⓎⓏ",
        "D": "⓪①②③④⑤⑥⑦⑧⑨",
    },
    "bubble_black": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "🅐🅑🅒🅓🅔🅕🅖🅗🅘🅙🅚🅛🅜🅝🅞🅟🅠🅡🅢🅣🅤🅥🅦🅧🅨🅩",
        "U": "🅐🅑🅒🅓🅔🅕🅖🅗🅘🅙🅚🅛🅜🅝🅞🅟🅠🅡🅢🅣🅤🅥🅦🅧🅨🅩",
        "D": "⓿❶❷❸❹❺❻❼❽❾",
    },
    "square": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "🄰🄱🄲🄳🄴🄵🄶🄷🄸🄹🄺🄻🄼🄽🄾🄿🅀🅁🅂🅃🅄🅅🅆🅇🅈🅉",
        "U": "🄰🄱🄲🄳🄴🄵🄶🄷🄸🄹🄺🄻🄼🄽🄾🄿🅀🅁🅂🅃🅄🅅🅆🅇🅈🅉",
        "D": "0123456789",
    },
    "negative_square": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "🅰🅱🅲🅳🅴🅵🅶🅷🅸🅹🅺🅻🅼🅽🅾🅿🆀🆁🆂🆃🆄🆅🆆🆇🆈🆉",
        "U": "🅰🅱🅲🅳🅴🅵🅶🅷🅸🅹🅺🅻🅼🅽🅾🅿🆀🆁🆂🆃🆄🆅🆆🆇🆈🆉",
        "D": "0123456789",
    },
    "fullwidth": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
        "U": "ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ",
        "D": "０１２３４５６７８９",
    },
    "small_caps": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘqʀꜱᴛᴜᴠᴡxʏᴢ",
        "U": "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘqʀꜱᴛᴜᴠᴡxʏᴢ",
        "D": "0123456789",
    },
    "superscript": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖqʳˢᵗᵘᵛʷˣʸᶻ",
        "U": "ᴬᴮᶜᴰᴱᶠᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾQᴿˢᵀᵁⱽᵂˣʸᶻ",
        "D": "⁰¹²³⁴⁵⁶⁷⁸⁹",
    },
    "subscript": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "ₐᵦ𝒸𝒹ₑ𝒻𝓰ₕᵢⱼₖₗₘₙₒₚqᵣₛₜᵤᵥwₓᵧ𝓏",
        "U": "ₐᵦ𝒸𝒹ₑ𝒻𝓰ₕᵢⱼₖₗₘₙₒₚqᵣₛₜᵤᵥwₓᵧ𝓏",
        "D": "₀₁₂₃₄₅₆₇₈₉",
    },
    "circled_neg": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "🅐🅑🅒🅓🅔🅕🅖🅗🅘🅙🅚🅛🅜🅝🅞🅟🅠🅡🅢🅣🅤🅥🅦🅧🅨🅩",
        "U": "🅐🅑🅒🅓🅔🅕🅖🅗🅘🅙🅚🅛🅜🅝🅞🅟🅠🅡🅢🅣🅤🅥🅦🅧🅨🅩",
        "D": "⓿❶❷❸❹❺❻❼❽❾",
    },
    "parenthesized": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "⒜⒝⒞⒟⒠⒡⒢⒣⒤⒥⒦⒧⒨⒩⒪⒫⒬⒭⒮⒯⒰⒱⒲⒳⒴⒵",
        "U": "⒜⒝⒞⒟⒠⒡⒢⒣⒤⒥⒦⒧⒨⒩⒪⒫⒬⒭⒮⒯⒰⒱⒲⒳⒴⒵",
        "D": "⑴⑵⑶⑷⑸⑹⑺⑻⑼⑽",
    },
    "regional": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "🇦🇧🇨🇩🇪🇫🇬🇭🇮🇯🇰🇱🇲🇳🇴🇵🇶🇷🇸🇹🇺🇻🇼🇽🇾🇿",
        "U": "🇦🇧🇨🇩🇪🇫🇬🇭🇮🇯🇰🇱🇲🇳🇴🇵🇶🇷🇸🇹🇺🇻🇼🇽🇾🇿",
        "D": "0123456789",
    },
    "squared": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "🄰🄱🄲🄳🄴🄵🄶🄷🄸🄹🄺🄻🄼🄽🄾🄿🅀🅁🅂🅃🅄🅅🅆🅇🅈🅉",
        "U": "🄰🄱🄲🄳🄴🄵🄶🄷🄸🄹🄺🄻🄼🄽🄾🄿🅀🅁🅂🅃🅄🅅🅆🅇🅈🅉",
        "D": "0123456789",
    },
    "fraktur": {
        "l": "abcdefghijklmnopqrstuvwxyz",
        "u": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "d": "0123456789",
        "L": "𝔞𝔟𝔠𝔡𝔢𝔣𝔤𝔥𝔦𝔧𝔨𝔩𝔪𝔫𝔬𝔭𝔮𝔯𝔰𝔱𝔲𝔳𝔴𝔵𝔶𝔷",
        "U": "𝔄𝔅ℭ𝔇𝔈𝔉𝔊ℌℑ𝔍𝔎𝔏𝔐𝔑𝔒𝔓𝔔ℜ𝔖𝔗𝔘𝔙𝔚𝔛𝔜ℨ",
        "D": "0123456789",
    },
}

_FONT_NAMES = list(_FONTS.keys())


def _stylize(text, font_key):
    """Map ASCII text to a stylized Unicode variant.

    Only a-z, A-Z, 0-9 are mapped. Anything else (Persian chars, emoji,
    spaces, punctuation) passes through unchanged.
    """
    fam = _FONTS.get(font_key)
    if not fam:
        return text
    out = []
    for ch in text:
        if 'a' <= ch <= 'z':
            out.append(fam['L'][ord(ch) - ord('a')])
        elif 'A' <= ch <= 'Z':
            out.append(fam['U'][ord(ch) - ord('A')])
        elif '0' <= ch <= '9':
            out.append(fam['D'][ord(ch) - ord('0')])
        else:
            out.append(ch)
    return ''.join(out)


# ── DB helpers (self-contained; uses ALTER TABLE IF NOT EXISTS pattern) ──
async def _ensure_columns():
    from bot.database import init_db, pool
    await init_db()
    async with pool.acquire() as conn:
        # These live on user_config now (see bot/database.py slim-schema).
        for col, decl in (
            ("rotating_font_on", "INTEGER DEFAULT 0"),
            ("rotating_font_base", "TEXT"),
            ("clock_name_on", "INTEGER DEFAULT 0"),
            ("clock_name_base", "TEXT"),
        ):
            try:
                await conn.execute(f"ALTER TABLE user_config ADD COLUMN IF NOT EXISTS {col} {decl}")
            except Exception as e:
                log.debug(f"ALTER {col} failed: {e}")


async def _read_state(uid):
    await _ensure_columns()
    from bot.database import pool
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_config (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", uid
        )
        row = await conn.fetchrow(
            "SELECT rotating_font_on, rotating_font_base, clock_name_on, clock_name_base "
            "FROM user_config WHERE user_id = $1", uid,
        )
    if not row:
        return {"font_on": False, "font_base": None, "clock_on": False, "clock_base": None}
    return {
        "font_on": bool(row["rotating_font_on"]),
        "font_base": row["rotating_font_base"],
        "clock_on": bool(row["clock_name_on"]),
        "clock_base": row["clock_name_base"],
    }


async def _write_state(uid, field, value):
    await _ensure_columns()
    from bot.database import pool
    allowed = {"rotating_font_on", "rotating_font_base", "clock_name_on", "clock_name_base"}
    if field not in allowed:
        raise ValueError("bad field")
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_config (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", uid
        )
        await conn.execute(f"UPDATE user_config SET {field} = $1 WHERE user_id = $2", value, uid)


# ── Loops ──────────────────────────────────────────────────────────
_FONT_INTERVAL = 600  # 10 minutes
_CLOCK_INTERVAL = 60  # 1 minute
_RUNNING = {}  # uid -> {"font": task, "clock": task}


async def _font_loop(client, uid):
    idx = 0
    while True:
        try:
            if not client.is_connected():
                await asyncio.sleep(10)
                continue
            state = await _read_state(uid)
            if not state["font_on"]:
                await asyncio.sleep(30)
                continue
            base = state["font_base"] or ""
            if not base:
                await asyncio.sleep(30)
                continue
            fam = _FONT_NAMES[idx % len(_FONT_NAMES)]
            styled = _stylize(base, fam)
            idx += 1
            try:
                await client(functions.account.UpdateProfileRequest(first_name=styled[:64]))
            except Exception as e:
                log.debug(f"[font-rot] update failed: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"[font-rot] loop error: {e}")
        await asyncio.sleep(_FONT_INTERVAL)


async def _clock_loop(client, uid):
    while True:
        try:
            if not client.is_connected():
                await asyncio.sleep(10)
                continue
            state = await _read_state(uid)
            if not state["clock_on"]:
                await asyncio.sleep(15)
                continue
            base = state["clock_base"] or ""
            if not base:
                await asyncio.sleep(15)
                continue
            now = datetime.datetime.now(pytz.timezone("Asia/Tehran"))
            stamp = now.strftime("%H:%M")
            name = f"{base} | {stamp}"[:64]
            try:
                await client(functions.account.UpdateProfileRequest(first_name=name))
            except Exception as e:
                log.debug(f"[clock] update failed: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"[clock] loop error: {e}")
        await asyncio.sleep(_CLOCK_INTERVAL)


def _ensure_loops(client, uid):
    runs = _RUNNING.setdefault(uid, {})
    if "font" not in runs or runs["font"].done():
        runs["font"] = asyncio.create_task(_font_loop(client, uid))
    if "clock" not in runs or runs["clock"].done():
        runs["clock"] = asyncio.create_task(_clock_loop(client, uid))


def register(client) -> None:
    p = config.PREFIX
    _ep = re.escape(p)
    me = {"id": None}

    async def _me_id():
        if me["id"] is None:
            try:
                m = await client.get_me()
                me["id"] = m.id
            except Exception:
                return None
        return me["id"]

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:فونت چرخشی|font rotate)(?:\s+(\S+))?$"))
    async def _font_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        arg = (event.pattern_match.group(1) or "").strip().lower()
        state = await _read_state(uid)
        if arg in ("روشن", "on"):
            base = state["font_base"]
            if not base:
                try:
                    m = await client.get_me()
                    base = (m.first_name or "").strip()
                except Exception:
                    base = ""
                if not base:
                    await event.edit("❌ نام فعلی خالی است. اول یک نام داشته باش.")
                    return
                await _write_state(uid, "rotating_font_base", base)
            await _write_state(uid, "rotating_font_on", 1)
            _ensure_loops(client, uid)
            await event.edit(
                f"✅ <b>فونت چرخشی روشن شد</b>\n\n"
                f"🎨 نام پایه: <code>{base}</code>\n"
                f"⏱ هر ۱۰ دقیقه یک فونت جدید اعمال می‌شود.\n"
                f"برای خاموش: <code>{p}فونت چرخشی خاموش</code>",
                parse_mode="html",
            )
            return
        if arg in ("خاموش", "off"):
            await _write_state(uid, "rotating_font_on", 0)
            base = state["font_base"]
            if base:
                try:
                    await client(functions.account.UpdateProfileRequest(first_name=base[:64]))
                except Exception:
                    pass
            await event.edit("🔴 فونت چرخشی خاموش شد و نام اصلی بازگردانده شد.")
            return
        # status
        status = "🟢 روشن" if state["font_on"] else "🔴 خاموش"
        await event.edit(
            f"🎨 <b>فونت چرخشی</b>\n\n"
            f"وضعیت: <b>{status}</b>\n"
            f"نام پایه: <code>{state['font_base'] or '—'}</code>\n\n"
            f"<code>{p}فونت چرخشی روشن</code>\n"
            f"<code>{p}فونت چرخشی خاموش</code>",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}(?:ساعت اسم|clock name)(?:\s+(\S+))?$"))
    async def _clock_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        arg = (event.pattern_match.group(1) or "").strip().lower()
        state = await _read_state(uid)
        if arg in ("روشن", "on"):
            base = state["clock_base"]
            if not base:
                try:
                    m = await client.get_me()
                    base = (m.first_name or "").strip()
                except Exception:
                    base = ""
                if not base:
                    await event.edit("❌ نام فعلی خالی است. اول یک نام داشته باش.")
                    return
                await _write_state(uid, "clock_name_base", base)
            await _write_state(uid, "clock_name_on", 1)
            _ensure_loops(client, uid)
            await event.edit(
                f"✅ <b>ساعت اسم روشن شد</b>\n\n"
                f"📝 نام پایه: <code>{base}</code>\n"
                f"⏱ هر ۱ دقیقه با ساعت تهران آپدیت می‌شود.\n"
                f"برای خاموش: <code>{p}ساعت اسم خاموش</code>",
                parse_mode="html",
            )
            return
        if arg in ("خاموش", "off"):
            await _write_state(uid, "clock_name_on", 0)
            base = state["clock_base"]
            if base:
                try:
                    await client(functions.account.UpdateProfileRequest(first_name=base[:64]))
                except Exception:
                    pass
            await event.edit("🔴 ساعت اسم خاموش شد و نام اصلی بازگردانده شد.")
            return
        status = "🟢 روشن" if state["clock_on"] else "🔴 خاموش"
        await event.edit(
            f"⏰ <b>ساعت در نام</b>\n\n"
            f"وضعیت: <b>{status}</b>\n"
            f"نام پایه: <code>{state['clock_base'] or '—'}</code>\n\n"
            f"<code>{p}ساعت اسم روشن</code>\n"
            f"<code>{p}ساعت اسم خاموش</code>",
            parse_mode="html",
        )

    # Try to start loops on register if the user had them enabled.
    async def _bootstrap():
        try:
            uid = await _me_id()
            if uid is None:
                return
            state = await _read_state(uid)
            if state["font_on"] or state["clock_on"]:
                _ensure_loops(client, uid)
                log.info(f"[profile_rotation] resumed loops for uid={uid}")
        except Exception as e:
            log.debug(f"[profile_rotation] bootstrap failed: {e}")

    try:
        asyncio.create_task(_bootstrap())
    except Exception:
        pass
