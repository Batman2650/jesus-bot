"""Panel plugin: `.پنل` opens an inline menu of features.

Speed optimizations:
- delete the `.پنل` command in PARALLEL with the inline query (not after)
- record panel_chat_id fire-and-forget (do not block on DB)

Thumbnail commands:
- .تنظیم عکس پنل              (reply to a photo) → save template & send to bot
- .تنظیم دایره پنل x,y,r      (fractions 0..1)  → circle position on template
- .حذف عکس پنل                                 → clear template
"""
import asyncio
import base64
import io
import os

from telethon import events

from selfbot.config import config


async def _send_banner_to_bot(client, me_id, template_bytes, circle, source_kind):
    """Send the raw template to the management bot so it can pre-upload the file and
    read the crop key. Returns True on success."""
    try:
        bot_user = (os.getenv("PANEL_BOT_USERNAME", "SelfJesusBot") or "SelfJesusBot").lstrip("@")
        caption = (f"PANEL_TEMPLATE uid={me_id} circle={circle}")
        bio = io.BytesIO(template_bytes)
        bio.name = "panel_template.jpg"
        await client.send_file(
            bot_user, bio, caption=caption,
            force_document=False,
            supports_streaming=False,
        )
        return True
    except Exception as e:
        print(f"[PANEL] send template to bot failed: {e}")
        return False


def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}تنظیم عکس پنل$"))
    async def panel_thumb_set(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        reply = await event.get_reply_message()
        if not reply or getattr(reply, "photo", None) is None:
            await event.edit(
                "⚠️ روی یک عکس ریپلای کن و بنویس <code>.تنظیم عکس پنل</code>.",
                parse_mode="html",
            )
            return
        await event.edit("⬇️ در حال آماده‌سازی عکس پنل...")
        try:
            data = await client.download_media(reply, file=bytes)
        except Exception as e:
            await event.edit(f"❌ دانلود ناموفق: <code>{e}</code>", parse_mode="html")
            return
        if not data:
            await event.edit("❌ عکس قابل دانلود نبود.", parse_mode="html")
            return
        if len(data) > 8 * 1024 * 1024:
            await event.edit("❌ حجم عکس بیش از ۸ مگابایت است.", parse_mode="html")
            return
        from bot.database import set_panel_thumb_template, get_panel_thumb_circle
        try:
            b64 = base64.b64encode(data).decode("ascii")
            await set_panel_thumb_template(me.id, b64)
        except Exception as e:
            await event.edit(f"❌ ذخیره در دیتابیس ناموفق: <code>{e}</code>", parse_mode="html")
            return
        try:
            circle = await get_panel_thumb_circle(me.id)
        except Exception:
            circle = "0.5,0.5,0.28"
        ok = await _send_banner_to_bot(client, me.id, data, circle, "photo")
        tail = "" if ok else "\n⚠️ ارسال به ربات ناموفق بود؛ thumbnail پنل ممکن است تا تلاش بعدی نمایش داده نشود."
        await event.edit(
            f"✅ <b>عکس پنل ثبت شد.</b>\n"
            f"دایره: <code>{circle}</code>{tail}\n\n"
            f"برای تغییر جای دایره: <code>{p}تنظیم دایره پنل 0.5,0.5,0.28</code>",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}تنظیم دایره پنل (.+)$"))
    async def panel_thumb_circle(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        raw = (event.pattern_match.group(1) or "").strip()
        parts = raw.split(",")
        if len(parts) != 3:
            await event.edit(
                f"⚠️ فرمت درست: <code>{p}تنظیم دایره پنل x,y,r</code> — مثلاً <code>0.5,0.5,0.28</code>",
                parse_mode="html",
            )
            return
        try:
            x, y, r = [float(v) for v in parts]
            if not (0 <= x <= 1 and 0 <= y <= 1 and 0 < r <= 0.5):
                raise ValueError
        except ValueError:
            await event.edit("⚠️ مقادیر باید بین ۰ و ۱ باشند (r ≤ 0.5).", parse_mode="html")
            return
        from bot.database import set_panel_thumb_circle, get_panel_thumb_template
        circle = f"{x},{y},{r}"
        await set_panel_thumb_circle(me.id, circle)
        tmpl_b64 = await get_panel_thumb_template(me.id)
        if tmpl_b64:
            try:
                raw_bytes = base64.b64decode(tmpl_b64)
                await _send_banner_to_bot(client, me.id, raw_bytes, circle, "photo")
            except Exception:
                pass
        await event.edit(
            f"✅ <b>دایره پنل تنظیم شد:</b> <code>{circle}</code>\n\n"
            f"(x و y مرکز دایره، r شعاع نسبی)\n",
            parse_mode="html",
        )

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}حذف عکس پنل$"))
    async def panel_thumb_clear(event: events.NewMessage.Event) -> None:
        me = await client.get_me()
        from bot.database import clear_panel_thumb_template
        await clear_panel_thumb_template(me.id)
        await event.edit("🗑 <b>عکس پنل حذف شد.</b>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پنل"))
    async def panel_cmd(event: events.NewMessage.Event) -> None:
        _bot_user = (os.getenv("PANEL_BOT_USERNAME", "SelfJesusBot") or "SelfJesusBot").lstrip("@")

        # Fire-and-forget: record the chat id without blocking the panel
        async def _record():
            try:
                me = await client.get_me()
                from bot.database import set_panel_chat_id
                await set_panel_chat_id(me.id, event.chat_id)
            except Exception as _e:
                print(f"[PANEL] could not save panel chat id: {_e}")
        asyncio.create_task(_record())

        # Delete the `.پنل` command in parallel with the inline query
        async def _del():
            try:
                await event.delete()
            except Exception:
                pass
        delete_task = asyncio.create_task(_del())

        try:
            results = await client.inline_query(_bot_user, 'panel')
        except Exception as e:
            await delete_task
            msg = str(e)
            hint = ""
            if "inline" in msg.lower() or "bot" in msg.lower():
                hint = "\n\n💡 نکته: Inline Mode ربات باید در @BotFather → /setinline فعال باشد."
            try:
                await event.edit(f"❌ خطا در باز کردن پنل: `{msg}`{hint}")
            except Exception:
                try:
                    await client.send_message(event.chat_id, f"❌ خطا: {msg}{hint}")
                except Exception:
                    pass
            return

        if not results:
            await delete_task
            try:
                await event.edit("❌ پنل خالی برگشت. مطمئن شو Inline Mode ربات در @BotFather فعال است.")
            except Exception:
                try:
                    await client.send_message(event.chat_id, "❌ پنل خالی برگشت.")
                except Exception:
                    pass
            return

        try:
            await results[0].click(event.chat_id)
        except Exception as e:
            await delete_task
            try:
                await event.edit(f"❌ ارسال پنل ناموفق: `{e}`")
            except Exception:
                try:
                    await client.send_message(event.chat_id, f"❌ ارسال پنل ناموفق: {e}")
                except Exception:
                    pass
            return
        await delete_task
