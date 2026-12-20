"""One Telegram session on disposable PostgreSQL. Never persist credentials here."""

import os
import re
import sys

from dotenv import load_dotenv

from app import bot
from tools.isolated import isolated


def read_key(name, label, pattern, hint):
    saved = os.getenv(name, "").strip()
    if saved and not re.fullmatch(pattern, saved):
        print(f"У сохранённого {name} неверный формат. Введи новое значение.")
        saved = ""
    if saved:
        label += " (Enter — оставить сохранённое значение)"
    elif name == "GROQ_API_KEY":
        label += " (Enter — без ИИ)"
    while True:
        value = input(label + " > ").strip()
        if name == "GROQ_API_KEY" and value == "-":
            return ""
        if not value:
            if saved or name == "GROQ_API_KEY":
                return saved
            raise SystemExit("Нужен токен Telegram из @BotFather. Для локального демо выбери 1.")
        if re.fullmatch(pattern, value):
            return value
        print(hint)


def credentials():
    print("Ключи видны при вставке. Останови запись и показ экрана. Ctrl+C — отмена.")
    if os.getenv("GROQ_API_KEY"):
        print("Чтобы отключить Groq на этот запуск, введи минус вместо ключа.")
    try:
        token = read_key(
            "BOT_TOKEN",
            "1. BOT_TOKEN из @BotFather",
            r"[0-9]+:[A-Za-z0-9_-]+",
            "Нужен токен Telegram целиком — цифры, двоеточие и секретная часть. "
            "Убери кавычки, ссылки и BOT_TOKEN=.",
        )
        key = read_key(
            "GROQ_API_KEY",
            "2. GROQ_API_KEY из Groq Console",
            r"gsk_[A-Za-z0-9_-]+",
            "Ключ Groq начинается с gsk_. Вставь только ключ или введи минус для запуска без ИИ.",
        )
    except EOFError, KeyboardInterrupt:
        raise SystemExit("Ввод отменён.") from None
    finally:
        if os.name == "nt" and sys.stdout.isatty():
            os.system("cls")
    os.environ.update(BOT_TOKEN=token, GROQ_API_KEY=key)


if __name__ == "__main__":
    load_dotenv()
    print("Тестовая сессия Telegram. После остановки временная база будет удалена.")
    credentials()
    print("Запускаю временную базу и проверяю подключение к Telegram…", flush=True)
    with isolated() as engine:
        bot.run(engine)
