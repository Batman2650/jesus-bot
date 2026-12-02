"""Panel plugin: `.پنل` opens an inline menu of features."""
from telethon import events
from telethon.tl.custom import Button

from selfbot.config import config
from bot.database import get_yaqoot

def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پنل"))
    async def panel_cmd(event: events.NewMessage.Event) -> None:
        print(f"[DEBUG] .پنل triggered by {event.sender_id}")
        me = await event.client.get_me()
        balance = await get_yaqoot(me.id)
        
        if balance <= 0:
            await event.edit("❌ **موجودی یاقوت شما به پایان رسیده است.**\n\nابتدا حساب خود را شارژ کنید.")
            return
            
        # Remember which chat the panel was opened in, so all notifications go there.
        try:
            from bot.database import set_panel_chat_id
            await set_panel_chat_id(me.id, event.chat_id)
        except Exception as _e:
            print(f"[PANEL] could not save panel chat id: {_e}")

        try:
            results = await client.inline_query('SelfJesusBot', 'panel')
            if not results:
                await event.edit("❌ پنل خالی برگشت. مطمئن شو Inline Mode ربات در @BotFather فعال است.")
                return
            await results[0].click(event.chat_id)
            await event.delete()
        except Exception as e:
            msg = str(e)
            hint = ""
            if "inline" in msg.lower() or "bot" in msg.lower():
                hint = "\n\n💡 نکته: Inline Mode ربات باید در @BotFather → /setinline فعال باشد."
            await event.edit(f"❌ خطا در باز کردن پنل: `{msg}`{hint}")

    @client.on(events.CallbackQuery())
    async def panel_callback(event: events.CallbackQuery.Event) -> None:
        data = event.data.decode('utf-8')
        try:
            if data == "feat_close":
                await event.delete()
            elif data == "feat_status":
                await event.answer("✅ سلف‌بات آنلاین است.", alert=True)
            elif data == "feat_saver":
                await event.answer("📸 قابلیت ذخیره زمان‌دار فعال است. فقط کافیه کسی برات عکس زمان‌دار بفرسته.", alert=True)
            elif data == "feat_voice":
                await event.answer("🎙 برای تبدیل متن به ویس از دستور .say <text> استفاده کن.", alert=True)
            elif data == "feat_music":
                await event.answer("🎵 برای جستجوی آهنگ از دستور .song <name> استفاده کن.", alert=True)
            elif data == "cat_games":
                await event.answer("🎮 بخش بازی‌ها (به‌زودی)", alert=True)
            elif data == "cat_tools":
                await event.answer("🛠 ابزارها: .جیزس [سوال] برای هوش مصنوعی (Grok+Gemini)", alert=True)
            elif data == "toggle_calc":
                from bot.database import toggle_feature
                me = await event.client.get_me()
                new = await toggle_feature(me.id, "calc_on")
                await event.answer("✅ ماشین‌حساب روشن شد" if new else "🔴 ماشین‌حساب خاموش شد", alert=True)
            elif data == "toggle_trans":
                from bot.database import toggle_feature
                me = await event.client.get_me()
                new = await toggle_feature(me.id, "trans_on")
                await event.answer("✅ ترجمه روشن شد" if new else "🔴 ترجمه خاموش شد", alert=True)
            elif data == "toggle_gdel":
                from bot.database import toggle_feature
                me = await event.client.get_me()
                new = await toggle_feature(me.id, "g_deleted")
                await event.answer("✅ ذخیره پیام‌های حذف‌شده روشن شد" if new else "🔴 ذخیره پیام‌های حذف‌شده خاموش شد", alert=True)
            elif data == "toggle_gedit":
                from bot.database import toggle_feature
                me = await event.client.get_me()
                new = await toggle_feature(me.id, "g_edited")
                await event.answer("✅ ذخیره پیام‌های ویرایش‌شده روشن شد" if new else "🔴 ذخیره پیام‌های ویرایش‌شده خاموش شد", alert=True)
            elif data == "toggle_gttl":
                from bot.database import toggle_feature
                me = await event.client.get_me()
                new = await toggle_feature(me.id, "g_selfdestruct")
                await event.answer("✅ ذخیره مدیای نابودشونده روشن شد" if new else "🔴 ذخیره مدیای نابودشونده خاموش شد", alert=True)
            elif data == "tool_ai_info":
                await event.answer("🧠 برای چت با AI از دستور .جیزس استفاده کن", alert=True)
            elif data == "tool_grok_info":
                await event.answer("⚡ Grok 2 فعال است — اولویت اول پاسخ‌دهی", alert=True)
            elif data == "cat_fun":
                await event.answer("👁 بخش نظارت و سرگرمی (به‌زودی)", alert=True)
            elif data == "cat_cheat":
                await event.answer("🎭 بخش تقلب (به‌زودی)", alert=True)
            elif data == "cat_security":
                await event.answer("🛡 بخش استاک و امنیت (به‌زودی)", alert=True)
        except Exception:
            pass
