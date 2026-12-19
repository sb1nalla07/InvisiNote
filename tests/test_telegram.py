import asyncio
from unittest.mock import AsyncMock

from aiogram import Bot
from aiogram.types import Update

from app.bot import build
from app.dialog import Dialog


def test_dispatch(db):
    async def scenario():
        dp = build(Dialog(db), {17})
        bot = Bot("12:" + "x" * 35)
        bot.send_message = AsyncMock()

        def event(i, text, chat=17, kind="private"):
            return Update.model_validate(
                {
                    "update_id": i,
                    "message": {
                        "message_id": i,
                        "date": 1780000000,
                        "text": text,
                        "from": {"id": 17, "first_name": "Demo", "is_bot": False},
                        "chat": {"id": chat, "type": kind},
                    },
                }
            )

        try:
            await dp.feed_update(bot, event(1, "/start", -17, "group"))
            await dp.feed_update(bot, event(2, "/start", 20))
            assert bot.send_message.await_count == 0
            for i, s in enumerate(["/start", "Москва", "Напомни через минуту купить подарок"], 3):
                await dp.feed_update(bot, event(i, s))
            assert bot.send_message.await_count == 3
            keyboard = bot.send_message.await_args.kwargs["reply_markup"]
            b = keyboard.inline_keyboard[0][0]
            assert b.text == "Подтвердить"
            # Replay a genuine Telegram-shaped callback through the dispatcher.
            bot.session.make_request = AsyncMock(return_value=True)
            callback = {
                "id": "abc",
                "from": {"id": 17, "is_bot": False, "first_name": "Demo"},
                "data": b.callback_data,
                "chat_instance": "demo",
                "message": event(6, "card").message.model_dump(by_alias=True),
            }
            await dp.feed_update(
                bot, Update.model_validate({"update_id": 7, "callback_query": callback})
            )
            assert "Сохранено" in bot.send_message.await_args.args[1]
        finally:
            await bot.session.close()

    asyncio.run(scenario())
