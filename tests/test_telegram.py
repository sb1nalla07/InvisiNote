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


def test_voice_before_fast_followup(db):
    import json
    from datetime import UTC, datetime, timedelta

    import httpx

    from app.ai import Gateway
    from app.reminders import deliver

    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/transcriptions"):
            assert b"voice.ogg" in request.content
            return httpx.Response(200, json={"text": "Купить подарок завтра."})
        assert json.loads(json.loads(request.content)["messages"][1]["content"]) == {
            "task": "Купить подарок"
        }
        result = json.dumps({"action": "Выбрать две идеи", "minutes": 3, "status": "task"})
        return httpx.Response(200, json={"choices": [{"message": {"content": result}}]})

    async def scenario():
        dialog = Dialog(db, Gateway("test", httpx.MockTransport(respond)))
        dp = build(dialog, {17})
        bot = Bot("12:" + "x" * 35)
        bot.send_message = AsyncMock()
        started, release = asyncio.Event(), asyncio.Event()

        async def download(voice, destination, **kwargs):
            started.set()
            await release.wait()
            destination.write(b"ogg")

        bot.download = AsyncMock(side_effect=download)

        def event(i, **body):
            return Update.model_validate(
                {
                    "update_id": i,
                    "message": {
                        "message_id": i,
                        "date": 1780000000,
                        **body,
                        "from": {"id": 17, "is_bot": False, "first_name": "Demo"},
                        "chat": {"id": 17, "type": "private"},
                    },
                }
            )

        try:
            dialog.handle(17, "/start")
            dialog.handle(17, "Москва")
            voice = event(
                1, voice={"duration": 3, "file_id": "x", "file_unique_id": "y", "file_size": 42}
            )
            first = asyncio.create_task(dp.feed_update(bot, voice))
            await asyncio.wait_for(started.wait(), 2)
            second = asyncio.create_task(dp.feed_update(bot, event(2, text="18:00")))
            await asyncio.wait({second}, timeout=0.1)
            release.set()
            await asyncio.gather(first, second)
            texts = [call.args[1] for call in bot.send_message.await_args_list]
            assert "Распознано" in texts[0] and "во сколько" in texts[1]
            assert "Черновик\nЗадача: Купить подарок" in texts[2] and "18:00" in texts[2]
            with db.connect() as c:
                assert c.exec_driver_sql("SELECT count(*) FROM alarms").scalar() == 0
            assert "Источник" not in texts[2] and "Выбрать две идеи" not in texts[2]
            keyboard = bot.send_message.await_args.kwargs["reply_markup"]
            button = keyboard.inline_keyboard[0][0]
            bot.session.make_request = AsyncMock(return_value=True)
            for i in [3, 4]:
                callback = {
                    "id": str(i),
                    "from": {"id": 17, "is_bot": False, "first_name": "Demo"},
                    "data": button.callback_data,
                    "chat_instance": "demo",
                    "message": event(3, text="card").message.model_dump(by_alias=True),
                }
                await dp.feed_update(
                    bot, Update.model_validate({"update_id": i, "callback_query": callback})
                )
            with db.connect() as c:
                assert c.exec_driver_sql("SELECT count(*) FROM tasks").scalar() == 1
                assert c.exec_driver_sql("SELECT count(*) FROM alarms").scalar() == 1
            saved = bot.send_message.await_args_list[3].args[1]
            assert "Источник · GPT-OSS" in saved and "Выбрать две идеи" in saved
            notify = AsyncMock()
            later = datetime.now(UTC) + timedelta(days=3)
            assert await deliver(db, notify, later)
            assert not await deliver(db, notify, later)
            notify.assert_awaited_once()
            assert notify.await_args.args[1]["text"] == (
                "Купить подарок\nПредлагаю сделать первый шаг: Выбрать две идеи. "
                "Займёт у вас около 3 минут."
            )
            assert [path.split("/")[-1] for path in calls] == ["transcriptions", "completions"]
        finally:
            release.set()
            await bot.session.close()

    asyncio.run(scenario())
