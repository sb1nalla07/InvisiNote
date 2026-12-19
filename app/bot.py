"""Private Telegram adapter. Run python -m app.bot from project root."""

import asyncio
import logging
import os
from contextlib import suppress
from io import BytesIO

from aiogram import Bot, Dispatcher
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)
from dotenv import load_dotenv

from app import db, reminders
from app.ai import Gateway
from app.dialog import Dialog, msg

log = logging.getLogger(__name__)


def private(m, uid, allowed):
    return (
        isinstance(m, Message)
        and m.chat.type == "private"
        and m.chat.id == uid
        and (not allowed or uid in allowed)
    )


def markup(out):
    return (
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t, callback_data=b) for t, b in row]
                for row in out["rows"]
            ]
        )
        if out["rows"]
        else None
    )


async def send(bot, owner, out):
    await bot.send_message(
        owner,
        out["text"],
        reply_markup=markup(out),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


def build(dialog, allowed):
    dp = Dispatcher()
    # Serialize conversations per stripe without growing a lock map with every sender.
    locks = [asyncio.Lock() for _ in range(64)]

    async def handle(bot, uid, **data):
        async with locks[uid % len(locks)]:
            try:
                for out in await asyncio.to_thread(dialog.handle, uid, **data):
                    await send(bot, uid, out)
            except Exception as exc:  # noqa: BLE001 - prevent payloads and tokens reaching logs
                log.error("Update failed: %s", type(exc).__name__)
                await send(
                    bot,
                    uid,
                    msg("Не удалось подтвердить результат. Проверь /tasks перед повтором."),
                )

    @dp.message()
    async def incoming(message: Message, bot: Bot):
        user = message.from_user
        if not user or not private(message, user.id, allowed):
            return
        data = {"msg_id": message.message_id}
        if message.voice:
            v = message.voice
            if not 0 < v.duration <= 30 or not v.file_size or v.file_size > 2_000_000:
                await send(bot, user.id, msg("Запиши до 30 секунд и 2 МБ или напиши текстом."))
                return
            with BytesIO() as buf:
                try:
                    await bot.download(v, destination=buf, timeout=12)
                except Exception:  # noqa: BLE001 - never emit the download URL
                    await send(bot, user.id, msg("Не удалось загрузить запись. Напиши текстом."))
                    return
                data["audio"] = (buf.getvalue(), v.duration)
        else:
            data["text"] = message.text or ""
        await handle(bot, user.id, **data)

    @dp.callback_query()
    async def clicked(callback: CallbackQuery, bot: Bot):
        uid = callback.from_user.id
        if not callback.data or not private(callback.message, uid, allowed):
            return
        with suppress(Exception):
            await callback.answer()
        await handle(bot, uid, button=callback.data)

    return dp


async def main(engine=None):
    load_dotenv()
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit(
            "Задай BOT_TOKEN в .env. Для проверки без Telegram запусти python -m tools.demo"
        )
    allowed = {int(x) for x in os.getenv("ALLOWED_IDS", "").split(",") if x.strip()}
    if engine is None:
        engine = db.engine_from_env()
        if os.getenv("RUN_MIGRATIONS") == "1":
            db.migrate(engine)
    db.recover(engine)
    api = Gateway(os.getenv("GROQ_API_KEY", ""))
    dialog = Dialog(engine, api)
    dp = build(dialog, allowed)
    async with Bot(token) as bot:
        await bot.set_my_commands(
            [
                BotCommand(command=c, description=t)
                for c, t in [
                    ("start", "Начать"),
                    ("tasks", "Активные дела"),
                    ("ai", "ИИ и голос"),
                    ("zone", "Часовой пояс"),
                    ("cancel", "Отменить ввод"),
                ]
            ]
        )
        await bot.delete_webhook(drop_pending_updates=False)
        worker = asyncio.create_task(reminders.run(engine, lambda uid, out: send(bot, uid, out)))
        try:
            await dp.start_polling(
                bot, close_bot_session=False, allowed_updates=["message", "callback_query"]
            )
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
            engine.dispose()


def run(engine=None):
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("app.ai").setLevel(logging.INFO)
    logging.getLogger("aiogram").disabled = True
    logging.getLogger("aiogram").setLevel(logging.CRITICAL)
    try:
        asyncio.run(main(engine))
    except Exception as error:  # noqa: BLE001 - avoid printing URLs with secrets
        raise SystemExit(
            f"Ошибка запуска ({type(error).__name__}). Проверь сеть, ключи и миграции."
        ) from None


if __name__ == "__main__":
    run()
