"""Panel plugin: `.پنل` opens an inline menu of features."""
from telethon import events
from telethon.tl.custom import Button

import os

from selfbot.config import config
from bot.database import get_yaqoot

def register(client) -> None:
    import re as _re
    _ep = _re.escape(config.PREFIX)
    p = config.PREFIX

    @client.on(events.NewMessage(outgoing=True, pattern=rf"^{_ep}پنل"))
    async def panel_cmd(event: events.NewMessage.Event) -> None:
        me = await event.client.get_me()
        
        # Remember which chat the panel was opened in, so all notifications go there.
        try:
            from bot.database import set_panel_chat_id
            await set_panel_chat_id(me.id, event.chat_id)
        except Exception as _e:
            print(f"[PANEL] could not save panel chat id: {_e}")

        try:
            _bot_user = (os.getenv("PANEL_BOT_USERNAME", "SelfJesusBot") or "SelfJesusBot").lstrip("@")
            results = await client.inline_query(_bot_user, 'panel')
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


