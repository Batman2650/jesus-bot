"""Premium (custom) emoji triggers for the selfbot.

Primary flow (one message, no reply needed)
  In Saved Messages send:
        .افزودن ایموجی پریمیوم ✨ 😁
  The first emoji is picked from Telegram's *premium* emoji picker, so the
  command message carries a `MessageEntityCustomEmoji` for it. The second
  emoji is the plain trigger. The selfbot stores
        {trigger: (document_id, emoji_char)}
  for this account in Postgres.

  From then on, whenever YOU send a message containing the trigger in any
  normal chat, the selfbot DELETES that message and RESENDS it with real
  MessageEntityCustomEmoji entities (Telegram renders <tg-emoji> reliably
  only when SENT, not when edited). The trigger is just a MARKER: each
  match is replaced by exactly ONE copy of the registered premium emoji,
  and the rest of the original text (if any) is kept as-is. A message
  consisting only of the trigger is re-sent as just the premium emoji.

Alternative flow (reply-based, kept for convenience)
  Reply to a message that contains a premium emoji and send `.پرمیوم 😁😁`.

Commands
  .افزودن ایموجی پریمیوم <premium> <plain>   -> register (in Saved Messages)
  .پرمیوم / .premium                          -> help
  .پرمیوم ها / .premium list                  -> list your triggers
  .پرمیوم حذف <trigger>                       -> delete a trigger

Offset note: Telethon's `html.parse` emits UTF-16 offsets (TL standard). We
hand Telethon the final HTML + parse_mode="html" and let it do the offset
math, instead of hand-rolling surrogate arithmetic.
"""
import logging
import re
import time

from telethon import events
from telethon.extensions.html import escape as _esc
from telethon.helpers import add_surrogate, del_surrogate
from telethon.tl.types import MessageEntityCustomEmoji

from selfbot.config import config

log = logging.getLogger("selfbot.premium_trigger")

_TTL = 15.0        # seconds before mappings are re-read from the DB
_CACHE = {}        # user_id -> (mappings, monotonic_ts)
_MAX_TEXT = 3500   # don't touch giant messages (avoid heavy re-parse)


def _invalidate(user_id):
    _CACHE.pop(user_id, None)


async def _load(user_id):
    # ── Feature gate ─────────────────────────────────────────────
    # Premium-emoji replacement is DISABLED until the operator provides a
    # dedicated inline bot (PREMIUM_BOT_TOKEN + PREMIUM_BOT_USERNAME).
    # Without that bot, non-premium accounts cannot render custom-emoji
    # entities at all — so we quietly no-op rather than delete the user's
    # messages and fall back to plain emoji. Adding both env vars enables
    # the feature automatically; no code change needed.
    import os as _os
    if not (_os.getenv("PREMIUM_BOT_TOKEN") or "").strip():
        return {}
    if not (_os.getenv("PREMIUM_BOT_USERNAME") or "").strip():
        return {}
    now = time.monotonic()
    cached = _CACHE.get(user_id)
    if cached and (now - cached[1]) < _TTL:
        return cached[0]
    try:
        from bot.database import get_premium_emojis, get_premium_trigger_on
        if not await get_premium_trigger_on(user_id):
            data = {}
        else:
            data = await get_premium_emojis(user_id)
    except Exception as exc:  # noqa: BLE001
        log.debug("premium_emoji load failed: %s", exc)
        data = {}
    _CACHE[user_id] = (data, now)
    return data


def _find_premium_entity(msg):
    """Return (document_id, emoji_char) for the first custom emoji in msg."""
    try:
        raw = msg.raw_text or ""
        if not raw:
            return None
        # Entity offsets are UTF-16, so slice the surrogate-expanded string.
        raw16 = add_surrogate(raw)
        for ent in (msg.entities or []):
            if isinstance(ent, MessageEntityCustomEmoji):
                emoji_char = del_surrogate(raw16[ent.offset:ent.offset + ent.length])
                return int(ent.document_id), (emoji_char or "✨")
    except Exception as exc:  # noqa: BLE001
        log.debug("find premium entity failed: %s", exc)
    return None


def _repeat_count(trigger, emoji_char):
    """How many premium copies to emit for this trigger match.

    The trigger is only a MARKER: regardless of how many emoji characters
    it contains (e.g. `😂😂`) it is replaced by exactly ONE copy of the
    registered premium emoji. Any other text in the message is preserved
    around it by the caller.
    """
    return 1


def _utf16_len(s: str) -> int:
    """Length of `s` in UTF-16 code units (Telegram entity offsets)."""
    return len(add_surrogate(s))


def register(client) -> None:
    p = re.escape(config.PREFIX)
    me = {"id": None}

    async def _me_id():
        if me["id"] is None:
            try:
                m = await client.get_me()
                me["id"] = m.id
            except Exception:
                return None
        return me["id"]

    _help_text = (
        "🌟 <b>ایموجی پریمیوم (Selfbot Inline)</b>\n"
        "<i>ایموجی پریمیوم تلگرام، خودکار در هر چت</i>\n\n"
        "<blockquote>یک ایموجی پریمیوم (ستاره‌دار) را یک‌بار ثبت کن؛ از آن به بعد هر جا ایموجی "
        "معمولیِ جایگزین را تایپ کنی، سلف‌بات پیام را ویرایش می‌کند و ایموجی پریمیوم را "
        "جایگزین می‌کند — بدون ربات.</blockquote>\n\n"
        "⚠️ ثبت فقط در <b>Saved Messages</b> انجام می‌شود و ایموجی اول باید از "
        "<b>پنل ایموجی پریمیوم (ستاره‌دار)</b> انتخاب شود.\n\n"
        "<b>① ثبت — روش اصلی</b>\n"
        "دستور + ایموجی پریمیوم (از پنل) + ایموجی معمولی جایگزین:\n"
        f"<code>{config.PREFIX}افزودن ایموجی پریمیوم ✨ 😁</code>\n\n"
        "<b>① ثبت — روش جایگزین (ریپلای)</b>\n"
        "روی پیام حاوی ایموجی پریمیوم ریپلای کن:\n"
        f"<code>{config.PREFIX}پرمیوم 😁😁</code>\n\n"
        "<b>② مشاهده</b>\n"
        f"<code>{config.PREFIX}پرمیوم ها</code>\n\n"
        "<b>③ حذف</b>\n"
        f"<code>{config.PREFIX}پرمیوم حذف 😁</code>\n\n"
        "<blockquote>💡 در مثال بالا، «✨» ایموجی پریمیوم است و «😁» ایموجی معمولیِ جایگزین؛ "
        "از این به بعد هر جا 😁 بنویسی، خودکار به ✨ پریمیوم تبدیل می‌شود.</blockquote>"
    )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}(?:پرمیوم|premium)(?:\s+([\s\S]*))?$"))
    async def _cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        args = (event.pattern_match.group(1) or "").strip()

        # ── help ──
        if not args or args.lower() in ("help", "راهنما", "?"):
            try:
                await event.edit(_help_text, parse_mode="html", link_preview=False)
            except Exception:
                pass
            return

        # ── list ──
        if args in ("ها", "list", "لیست"):
            data = await _load(uid)
            if not data:
                try:
                    await event.edit("📭 هیچ trigger ثبت نشده.", parse_mode="html")
                except Exception:
                    pass
                return
            lines = ["🌟 <b>Trigger های ایموجی پریمیوم تو:</b>", ""]
            for trig, (doc_id, emo) in list(data.items())[:50]:
                preview = f'<tg-emoji emoji-id="{doc_id}">{_esc(emo or "✨")}</tg-emoji>'
                lines.append(f"• <code>{_esc(trig)}</code> → {preview}")
            try:
                await event.edit("\n".join(lines), parse_mode="html", link_preview=False)
            except Exception:
                pass
            return

        # ── delete ──
        if args.startswith("حذف ") or args.startswith("del "):
            trig = args.split(" ", 1)[1].strip()
            if not trig:
                try:
                    await event.edit("❌ trigger خالیه.", parse_mode="html")
                except Exception:
                    pass
                return
            try:
                from bot.database import remove_premium_emoji
                await remove_premium_emoji(uid, trig)
                _invalidate(uid)
            except Exception as exc:  # noqa: BLE001
                try:
                    await event.edit(f"❌ حذف نشد: {_esc(str(exc))}", parse_mode="html")
                except Exception:
                    pass
                return
            try:
                await event.edit(f"✅ حذف شد: <code>{_esc(trig)}</code>", parse_mode="html")
            except Exception:
                pass
            return

        # ── register (reply-based, legacy) ──
        trig = args
        replied = await event.get_reply_message()
        if not replied:
            try:
                await event.edit(
                    "❌ باید روی یه پیام حاوی <b>ایموجی پریمیوم</b> ریپلای کنی.\n\n"
                    f"مثال: <code>{config.PREFIX}پرمیوم 😁😁</code>",
                    parse_mode="html",
                )
            except Exception:
                pass
            return
        target = _find_premium_entity(replied)
        if not target:
            try:
                await event.edit("❌ پیام ریپلای‌شده <b>ایموجی پریمیوم</b> نداره.", parse_mode="html")
            except Exception:
                pass
            return
        doc_id, emoji_char = target
        try:
            from bot.database import add_premium_emoji
            await add_premium_emoji(uid, trig, doc_id, emoji_char)
            _invalidate(uid)
        except Exception as exc:  # noqa: BLE001
            try:
                await event.edit(f"❌ ذخیره نشد: {_esc(str(exc))}", parse_mode="html")
            except Exception:
                pass
            return
        preview = f'<tg-emoji emoji-id="{doc_id}">{_esc(emoji_char)}</tg-emoji>'
        try:
            await event.edit(
                "✅ <b>ثبت شد</b>\n\n"
                f"Trigger: <code>{_esc(trig)}</code>\n"
                f"ایموجی: {preview}\n\n"
                "<blockquote>از این به بعد هر جا این trigger رو تایپ کنی، خودکار تبدیل می‌شه.</blockquote>",
                parse_mode="html",
                link_preview=False,
            )
        except Exception:
            pass

    _add_help = (
        "🌟 <b>افزودن ایموجی پریمیوم</b>\n\n"
        "<blockquote>این دستور <b>فقط در Saved Messages</b> (پیام‌های ذخیره‌شده) کار می‌کنه. "
        "ایموجی پریمیوم رو از پنل ایموجی پریمیوم تلگرام انتخاب کن، نه اینکه تایپ کنی — "
        "وگرنه به‌عنوان ایموجی معمولی شناخته می‌شه و ثبت نمی‌شه.</blockquote>\n\n"
        "<b>فرمت:</b>\n"
        f"<code>{config.PREFIX}افزودن ایموجی پریمیوم (ایموجی پریمیوم) (ایموجی معمولی)</code>\n\n"
        "<b>مثال:</b>\n"
        f"<code>{config.PREFIX}افزودن ایموجی پریمیوم ✨ 😁</code>\n\n"
        "<blockquote>توضیح: اولین ایموجی باید از پنل پریمیوم انتخاب بشه (ستاره‌دار). "
        "دومین ایموجی، همون ایموجی معمولیه که بعداً تایپ می‌کنی و خودکار جایگزین می‌شه.</blockquote>\n\n"
        "<b>بعد از ثبت:</b> هر جا ایموجی معمولی رو تایپ کنی، سلف‌بات همون پیام رو "
        "ویرایش می‌کنه و ایموجی پریمیوم رو جایگزین می‌کنه.\n\n"
        f"<b>مشاهده لیست:</b> <code>{config.PREFIX}پرمیوم ها</code>\n"
        f"<b>حذف:</b> <code>{config.PREFIX}پرمیوم حذف 😁</code>"
    )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{p}افزودن\s+ایموجی\s+پریمیوم(?:\s+([\s\S]*))?$"))
    async def _add_cmd(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        msg = event.message
        raw = msg.raw_text or ""

        # Find the premium (custom) emoji entity inside THIS command message.
        premium_ent = None
        try:
            for ent in (msg.entities or []):
                if isinstance(ent, MessageEntityCustomEmoji):
                    premium_ent = ent
                    break
        except Exception:
            premium_ent = None

        if premium_ent is None:
            # No premium emoji in the command -> show tutorial.
            try:
                await event.edit(_add_help, parse_mode="html", link_preview=False)
            except Exception:
                pass
            return

        # Must be in Saved Messages (self chat).
        try:
            in_saved = bool(event.is_private) and int(event.chat_id) == int(uid)
        except Exception:
            in_saved = False
        if not in_saved:
            try:
                await event.edit(
                    "⚠️ <b>این دستور باید حتما در Saved Messages فرستاده بشه.</b>\n\n"
                    "<blockquote>دلیل: سلف‌بات باید بتونه پیام حاوی ایموجی پریمیوم رو در حافظه "
                    "همون چت Saved Messages نگه داره و از اون‌جا ایموجی رو شناسایی کنه. "
                    "اگه توی چت دیگه‌ای بفرستی، ممکنه بعداً با پاک شدن پیام، آیدی ایموجی از دست بره.</blockquote>\n\n"
                    f"اینجا برو: <b>Saved Messages</b> → و دوباره بزن:\n"
                    f"<code>{config.PREFIX}افزودن ایموجی پریمیوم (ایموجی پریمیوم) (ایموجی معمولی)</code>",
                    parse_mode="html",
                    link_preview=False,
                )
            except Exception:
                pass
            return

        # Extract premium emoji char + document_id.
        try:
            raw16 = add_surrogate(raw)
            doc_id = int(premium_ent.document_id)
            emoji_char = del_surrogate(
                raw16[premium_ent.offset:premium_ent.offset + premium_ent.length]
            ) or "✨"
        except Exception:
            try:
                await event.edit("❌ نتونستم ایموجی پریمیوم رو تشخیص بدم.", parse_mode="html")
            except Exception:
                pass
            return

        # Trigger = everything AFTER the premium emoji (stripped).
        try:
            tail16 = raw16[premium_ent.offset + premium_ent.length:]
            trigger = del_surrogate(tail16).strip()
        except Exception:
            trigger = ""

        if not trigger:
            try:
                await event.edit(
                    "❌ ایموجی معمولی (جایگزین) رو بعد از ایموجی پریمیوم بنویس.\n\n"
                    f"<b>مثال:</b> <code>{config.PREFIX}افزودن ایموجی پریمیوم ✨ 😁</code>\n\n"
                    "<blockquote>یه ایموجی پریمیوم از پنل پریمیوم بذار، سپس یه ایموجی معمولی "
                    "که می‌خوای تایپش کنی و خودکار جایگزین بشه.</blockquote>",
                    parse_mode="html",
                )
            except Exception:
                pass
            return

        if len(trigger) > 12:
            try:
                await event.edit("❌ ایموجی جایگزین خیلی طولانیه (حداکثر ۱۲ کاراکتر).", parse_mode="html")
            except Exception:
                pass
            return

        # Persist.
        try:
            from bot.database import add_premium_emoji
            await add_premium_emoji(uid, trigger, doc_id, emoji_char)
            _invalidate(uid)
        except Exception as exc:  # noqa: BLE001
            try:
                await event.edit(f"❌ ذخیره نشد: {_esc(str(exc))}", parse_mode="html")
            except Exception:
                pass
            return

        preview = f'<tg-emoji emoji-id="{doc_id}">{_esc(emoji_char)}</tg-emoji>'
        try:
            await event.edit(
                "✅ <b>ثبت شد</b>\n\n"
                f"ایموجی پریمیوم: {preview}\n"
                f"ایموجی جایگزین (trigger): <code>{_esc(trigger)}</code>\n\n"
                f"<blockquote>از این به بعد هر جا <code>{_esc(trigger)}</code> رو تایپ کنی، "
                "خودکار تبدیل به ایموجی پریمیوم می‌شه.</blockquote>",
                parse_mode="html",
                link_preview=False,
            )
        except Exception:
            pass

    @client.on(events.NewMessage(outgoing=True))
    async def _on_outgoing(event: events.NewMessage.Event) -> None:
        uid = await _me_id()
        if uid is None:
            return
        # Never rewrite our own Saved Messages: guardian logs live there.
        try:
            if event.is_private and int(event.chat_id) == int(uid):
                return
        except Exception:
            return
        msg = event.message
        # Loop guard: skip messages sent via an inline bot (our own premium
        # resend path sets via_bot). Otherwise the replacement text could
        # match the trigger again and produce an infinite send/delete loop.
        try:
            if getattr(msg, "via_bot_id", None) or getattr(msg, "via_bot", None):
                return
        except Exception:
            pass
        # Media messages carry captions; editing would drop the media.
        if msg.media or msg.gif:
            return
        text = event.raw_text or ""
        if not text or len(text) > _MAX_TEXT:
            return
        if text.lstrip().startswith(config.PREFIX):
            return

        mappings = await _load(uid)
        if not mappings:
            return

        hits = []
        for trig, (doc_id, emo) in mappings.items():
            if not trig:
                continue
            start = 0
            while True:
                i = text.find(trig, start)
                if i < 0:
                    break
                hits.append((i, i + len(trig), doc_id, emo))
                start = i + len(trig)
        if not hits:
            return

        # Earliest start wins; on tie the longer match wins.
        hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
        clean = []
        last_end = -1
        for hit in hits:
            if hit[0] < last_end:
                continue
            clean.append(hit)
            last_end = hit[1]

        # Build the replacement as plain text + real custom-emoji entities.
        # Telegram only renders <tg-emoji> reliably when the message is SENT
        # with MessageEntityCustomEmoji entities — editing an existing
        # message often silently drops the custom emoji. So we delete the
        # original and send a fresh message with proper formatting_entities.
        out_parts = []
        new_entities = []
        u16 = 0
        last = 0
        for s, e, doc_id, emo in clean:
            chunk = text[last:s]
            out_parts.append(chunk)
            u16 += _utf16_len(chunk)
            emo_char = emo or "✨"
            L = _utf16_len(emo_char)
            n = _repeat_count(text[s:e], emo_char)
            for _ in range(n):
                out_parts.append(emo_char)
                new_entities.append(MessageEntityCustomEmoji(
                    offset=u16, length=L, document_id=int(doc_id),
                ))
                u16 += L
            last = e
        out_parts.append(text[last:])
        new_text = "".join(out_parts)

        if not new_entities or new_text == text:
            return

        # Preserve reply linkage, if any.
        reply_to = None
        try:
            reply_to = msg.reply_to_msg_id
        except Exception:
            reply_to = None

        # ── Try inline-bot route first (works for NON-premium accounts) ──
        # Telegram only accepts MessageEntityCustomEmoji from premium accounts
        # (or bots). For non-premium accounts, direct sends get downgraded to
        # plain emoji. The workaround used by real selfbots: send via an inline
        # bot (via_bot). Our own management bot serves an inline result with
        # real custom-emoji entities; the selfbot queries + clicks it, so the
        # message arrives with `via_bot` set and premium emoji intact.
        import os as _os
        # Premium emoji can route through a DEDICATED bot (owned by a Premium
        # account) while the main management bot keeps serving panels etc.
        # PREMIUM_BOT_USERNAME takes precedence; fall back to PANEL_BOT_USERNAME
        # for single-bot setups.
        bot_user = (
            _os.getenv("PREMIUM_BOT_USERNAME")
            or _os.getenv("PANEL_BOT_USERNAME")
            or "SelfJesusBot"
        ).lstrip("@")
        via_bot_sent = False
        if bot_user:
            token = None
            try:
                from bot.database import store_premium_send
                ent_json = [
                    {"offset": int(e.offset), "length": int(e.length),
                     "document_id": int(e.document_id)}
                    for e in new_entities
                ]
                token = await store_premium_send(uid, new_text, ent_json)
            except Exception as exc:  # noqa: BLE001
                log.warning("[premium] store_premium_send failed: %s", exc)
                token = None
            if token:
                results = None
                try:
                    results = await client.inline_query(bot_user, f"prem:{token}")
                except Exception as exc:  # noqa: BLE001
                    log.warning("[premium] inline_query failed: %s", exc)
                if results:
                    try:
                        await results[0].click(event.chat_id)
                        via_bot_sent = True
                    except Exception as exc:  # noqa: BLE001
                        log.warning("[premium] inline click failed: %s", exc)
            if via_bot_sent:
                try:
                    await event.delete()
                except Exception as exc:  # noqa: BLE001
                    log.debug("[premium] delete original failed: %s", exc)
                log.info("[premium] resent via inline bot %s", bot_user)
                return

        # ── Resolve input peer (fallback for premium accounts) ──
        # Sending to a raw chat_id can fail with
        #   "Could not find the input entity for PeerUser(...)"
        # when Telethon has not cached that chat's access_hash. For
        # outgoing messages in a private chat, `from_id` is ourselves,
        # so the *other* user never ends up in the cache. We must
        # explicitly resolve (and thus cache) the peer before sending.
        peer_input = None
        try:
            peer_input = event.input_chat
        except Exception:
            peer_input = None
        if peer_input is None:
            try:
                peer_input = await client.get_input_entity(event.chat_id)
                log.info(
                    "[premium] resolved input peer via get_input_entity(%s)",
                    event.chat_id,
                )
            except Exception as exc:  # noqa: BLE001
                # Last attempt: resolve via the full peer_id (PeerUser/PeerChannel/PeerChat)
                try:
                    peer_input = await client.get_input_entity(event.peer_id)
                    log.info(
                        "[premium] resolved input peer via get_input_entity(%r)",
                        event.peer_id,
                    )
                except Exception as exc2:  # noqa: BLE001
                    log.warning(
                        "[premium] cannot resolve input peer for chat_id=%s peer_id=%r: %s | %s",
                        event.chat_id, event.peer_id, exc, exc2,
                    )
                    return

        target = peer_input

        # ── Resend path (NEVER edit — Telegram cannot render custom emoji
        #    on edit; only SEND with MessageEntityCustomEmoji works) ──
        # Three attempts, each strictly "delete + send":
        #   1) Raw MTProto SendMessageRequest with MessageEntityCustomEmoji
        #      (what official clients do; most reliable)
        #   2) High-level client.send_message(formatting_entities=...)
        #   3) Plain resend (fallback — no premium entities)
        # The original message is deleted only after ONE send succeeds, so
        # nothing is lost if every attempt fails.
        import random as _random
        from telethon.tl.functions.messages import SendMessageRequest
        try:
            from telethon.tl.types import InputReplyToMessage
        except Exception:  # noqa: BLE001
            InputReplyToMessage = None  # type: ignore

        _reply_obj = None
        if reply_to and InputReplyToMessage is not None:
            try:
                _reply_obj = InputReplyToMessage(reply_to_msg_id=reply_to)
            except Exception:
                _reply_obj = None

        sent = None

        # 1) Raw MTProto (explicit entities, explicit input peer)
        try:
            req = SendMessageRequest(
                peer=target,
                message=new_text,
                entities=new_entities,
                random_id=_random.randint(-(2 ** 63), 2 ** 63 - 1),
                reply_to=_reply_obj,
            )
            sent = await client(req)
        except Exception as exc:  # noqa: BLE001
            log.warning("[premium] raw SendMessageRequest failed: %s", exc)

        # 2) High-level send_message with formatting_entities
        if sent is None:
            try:
                send_kwargs = {"formatting_entities": new_entities}
                if reply_to:
                    send_kwargs["reply_to"] = reply_to
                sent = await client.send_message(target, new_text, **send_kwargs)
            except Exception as exc:  # noqa: BLE001
                log.warning("[premium] high-level send_message failed: %s", exc)

        # 3) Plain resend fallback (no premium entities — only if 1&2 failed)
        if sent is None:
            try:
                send_kwargs = {}
                if reply_to:
                    send_kwargs["reply_to"] = reply_to
                sent = await client.send_message(target, new_text, **send_kwargs)
                log.warning("[premium] fell back to PLAIN resend (no custom emoji)")
            except Exception as exc:  # noqa: BLE001
                log.warning("[premium] plain resend failed: %s", exc)

        # Delete original only after a successful send.
        if sent is not None:
            try:
                await event.delete()
            except Exception as exc:  # noqa: BLE001
                log.debug("[premium] delete original failed: %s", exc)
            return

        # If we get here, every send failed — leave the original message
        # intact rather than editing it into a plain emoji.
        log.warning("[premium] all resend attempts failed; original kept")
