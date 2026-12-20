"""Private Telegram adapter. Run python -m app.bot from project root."""

import asyncio
import logging
import os
from contextlib import suppress
from io import BytesIO

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramNetworkError, TelegramNotFound, TelegramUnauthorizedError
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LinkPreviewOptions,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    WebAppInfo,
)
from aiogram.utils.token import TokenValidationError
from dotenv import load_dotenv
from sqlalchemy.exc import SQLAlchemyError

from app import db, reminders, runtime
from app.ai import Gateway
from app.clock import clock_url, serve_clock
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
    if out.get("remove_keyboard"):
        return ReplyKeyboardRemove()
    if out.get("web_app"):
        launch = KeyboardButton(
            text="Использовать время устройства", web_app=WebAppInfo(url=out["web_app"])
        )
        return ReplyKeyboardMarkup(
            keyboard=[[launch]], resize_keyboard=True, one_time_keyboard=True
        )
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
        if message.text == "/id":
            await send(bot, user.id, msg(f"Твой Telegram ID — {user.id}"))
            return
        # Lock before the download so a fast follow-up cannot overtake the voice.
        async with locks[user.id % len(locks)]:
            data = {"msg_id": message.message_id}
            if message.web_app_data:
                data["device_data"] = message.web_app_data.data
            elif message.voice:
                v = message.voice
                if not 0 < v.duration <= 30 or not v.file_size or v.file_size > 2_000_000:
                    await send(bot, user.id, msg("Запиши до 30 секунд и 2 МБ или напиши текстом."))
                    return
                with BytesIO() as buf:
                    try:
                        await bot.download(v, destination=buf, timeout=12)
                    except Exception:  # noqa: BLE001 - never emit the download URL
                        await send(
                            bot, user.id, msg("Не удалось загрузить запись. Напиши текстом.")
                        )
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
        async with locks[uid % len(locks)]:
            with suppress(Exception):
                await callback.answer()
            await handle(bot, uid, button=callback.data)

    return dp


async def check_telegram(bot):
    identity = await bot.me()
    if (await bot.get_webhook_info()).url:
        raise SystemExit(
            "У бота уже настроен webhook. Настройки не изменены. "
            "Для демо создай отдельного бота через @BotFather."
        )
    return identity.username


def database_hint(url):
    """Read only the current role's database names. Never migrate or switch targets."""
    probe = db.make_engine(url.set(database="postgres"))
    try:
        with probe.begin() as conn:
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '4s'")
            names = (
                conn.exec_driver_sql(
                    """SELECT datname FROM pg_catalog.pg_database
                WHERE NOT datistemplate AND datallowconn AND datname <> 'postgres'
                  AND datdba = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user)
                  AND pg_catalog.has_database_privilege(oid, 'CONNECT')
                ORDER BY datname LIMIT 2"""
                )
                .scalars()
                .all()
            )
    except SQLAlchemyError:
        return "[PG-LOOKUP] Нет доступа к каталогу. Уточни имя базы у поддержки Amvera."
    finally:
        probe.dispose()
    if not names:
        return "[PG-EMPTY] У этой роли нет доступных собственных баз. Сверь проект и DB_USER."
    if len(names) != 1:
        return "[PG-MULTIPLE] Несколько баз у одного владельца. Уточни имя базы InvisiNote."
    name = names[0]
    if (
        not name.isprintable()
        or name.strip() != name
        or name == url.password
        or name.startswith("gsk_")
    ):
        return "[PG-LOOKUP] Проверь имя базы в Amvera. Вывод значения скрыт."
    return f"[PG-FOUND] DB_NAME={name}"


async def main(engine=None):
    load_dotenv()
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit(
            "Задай BOT_TOKEN в .env. Для проверки без Telegram запусти python -m tools.demo"
        )
    try:
        allowed = {int(x) for x in os.getenv("ALLOWED_IDS", "").split(",") if x.strip()}
        if any(uid <= 0 for uid in allowed):
            raise ValueError
    except ValueError:
        raise SystemExit("ALLOWED_IDS должен содержать числовые ID через запятую.") from None
    if engine is not None:
        await serve(engine, token, allowed)
        return
    engine = db.engine_from_env()
    try:
        async with runtime.production(engine, os.getenv("RUN_MIGRATIONS") == "1") as session:
            await serve(engine, token, allowed, session)
    except SQLAlchemyError as error:
        if pg_problem(error)[0] == "PG-NAME" and not os.getenv("DATABASE_URL", "").strip():
            raise SystemExit("PostgreSQL [PG-NAME] " + database_hint(engine.url)) from None
        raise
    finally:
        engine.dispose()


async def serve(engine, token, allowed, session=None):
    api = Gateway(os.getenv("GROQ_API_KEY", "").strip(), demo=session is None)
    url = clock_url(os.getenv("CLOCK_ORIGIN", ""))
    dialog = Dialog(engine, api, url)
    dp = build(dialog, allowed)
    async with Bot(token) as bot, serve_clock(url):
        username = await check_telegram(bot)
        await bot.set_my_commands(
            [
                BotCommand(command=c, description=t)
                for c, t in [
                    ("start", "Начать"),
                    ("tasks", "Мои дела"),
                    ("help", "О данных и времени"),
                    ("cancel", "Отменить ввод"),
                    ("id", "Мой Telegram ID"),
                ]
            ]
        )
        db.recover(engine)
        print(f"Telegram подключён. Открой https://t.me/{username} и отправь /start.", flush=True)
        print("Доступ по списку ALLOWED_IDS." if allowed else "Доступ открыт в личных чатах.")
        print(
            "ИИ и голос подключены автоматически. Проверь источник шага в сохранённой карточке."
            if api.key
            else "Без Groq доступны только демонстрационные примеры."
            if api.demo
            else "Нет GROQ_API_KEY. Новые задачи недоступны, сохранённые таймеры работают."
        )
        if session is None:
            print("До получения напоминания оставь окно открытым. Остановка Ctrl+C.", flush=True)
        else:
            print("Постоянное хранение включено. Запускаю опрос Telegram.", flush=True)
        worker = asyncio.create_task(
            reminders.run(engine, lambda uid, out: send(bot, uid, out), allowed=allowed)
        )
        polling = asyncio.create_task(
            dp.start_polling(
                bot, close_bot_session=False, allowed_updates=["message", "callback_query"]
            )
        )
        tasks = [worker, polling]
        if session is not None:
            tasks.append(asyncio.create_task(runtime.watch(session)))
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def pg_problem(error):
    """Use a fixed list of hints. Driver text may contain credentials, SQL or a DSN."""
    original = getattr(error, "orig", None)
    state = getattr(original, "sqlstate", None)
    detail = str(original).casefold()

    def matches(*fragments):
        return any(part in detail for part in fragments)

    if state in ("28P01", "28000") or matches(
        "password authentication failed",
        "no password supplied",
        "не прошёл проверку",
        "не прошел проверку",
        "аутентификац",
        "проверку подлинности",
        "authentication failed",
    ):
        return "PG-AUTH", "Сверь DB_USER и секрет DB_PASSWORD с учётной записью PostgreSQL."
    if state == "3D000" or (
        matches("database ", "база данных") and matches("does not exist", "не существует")
    ):
        return "PG-NAME", "Укажи в DB_NAME имя созданной базы, а не название проекта Amvera."
    if state == "42501" or matches("permission denied", "недостаточно прав", "нет доступа"):
        return "PG-RIGHTS", "Проверь DB_USER и его права на схему и таблицы базы InvisiNote."
    if state == "25006" or matches("read-only", "только для чтения"):
        return "PG-READONLY", "Для DB_HOST выбери внутренний адрес для записи с окончанием -rw."
    if state in ("42P01", "3F000", "42P07", "42703", "42710"):
        return "PG-SCHEMA", "Сверь DB_NAME и состояние миграций. Не удаляй таблицы."
    if state == "53300" or matches("too many clients", "too many connections", "connection slots"):
        return "PG-LIMIT", "На сервере закончились доступные подключения. Проверь число реплик."
    if state == "57P03" or matches("database system is starting", "database system is shutting"):
        return "PG-STARTING", "Дождись готовности PostgreSQL и перезапусти приложение."
    if matches(
        "resolve host",
        "could not translate host",
        "name or service not known",
        "name resolution",
        "nodename nor servname",
        "getaddrinfo",
        "имя узла",
        "name does not resolve",
    ):
        return "PG-HOST", "Не найден сервер. Сверь DB_HOST с внутренним доменом -rw и регион."
    if matches("timeout", "timed out", "время ожидания", "тайм-аут"):
        return "PG-TIMEOUT", "Сервер не ответил вовремя. Проверь регион, адрес и готовность базы."
    if matches("connection refused", "отказано в соединении", "подключение отклонено"):
        return "PG-PORT", "Сервер отклонил соединение. Проверь готовность базы и DB_PORT (5432)."
    if matches("no pg_hba.conf", "ssl error", "certificate verify", "server does not support ssl"):
        return "PG-ACCESS", "Проверь внутренний адрес и параметры доступа к PostgreSQL."
    if getattr(error, "statement", None):
        return "PG-QUERY", "Ошибка запроса. Проверь миграции и журнал PostgreSQL."
    return "PG-CONNECT", "Проверь журнал PostgreSQL за тот же момент времени."


def run(engine=None):
    print("InvisiNote | UX-2 | PG-DIAG-3", flush=True)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("app.ai").setLevel(logging.INFO)
    logging.getLogger("aiogram").disabled = True
    logging.getLogger("aiogram").setLevel(logging.CRITICAL)
    try:
        asyncio.run(main(engine))
    except SQLAlchemyError as error:
        code, hint = pg_problem(error)
        raise SystemExit(f"PostgreSQL [{code}] {hint}") from None
    except TokenValidationError, TelegramUnauthorizedError:
        raise SystemExit("Проверь BOT_TOKEN. Скопируй токен целиком у @BotFather.") from None
    except TelegramNotFound as error:
        method = type(error.method).__name__
        if method == "GetMe":
            raise SystemExit(
                "TelegramNotFound (getMe). Не удалось найти бота. Проверь BOT_TOKEN "
                "у @BotFather и вставь действующий токен целиком. Ключ Groq здесь не используется."
            ) from None
        raise SystemExit(
            f"TelegramNotFound ({method}). Telegram не нашёл запрошенный ресурс. "
            "Проверь настройки бота у @BotFather."
        ) from None
    except TelegramNetworkError:
        raise SystemExit("Нет соединения с Telegram. Проверь сеть и повтори запуск.") from None
    except Exception as error:  # noqa: BLE001 - avoid printing URLs with secrets
        raise SystemExit(
            f"Ошибка запуска ({type(error).__name__}). Проверь сеть, ключи и миграции."
        ) from None


if __name__ == "__main__":
    run()
