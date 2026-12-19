"""One Telegram session on disposable PostgreSQL. Never persist credentials here."""

import os
from getpass import getpass

from dotenv import load_dotenv

from app import bot
from tools.isolated import isolated


def credentials():
    token = (os.getenv("BOT_TOKEN") or getpass("BOT_TOKEN (ввод скрыт): ")).strip()
    if not token:
        raise SystemExit("Нужен токен Telegram из @BotFather. Для локального демо выбери 1.")
    key = (
        os.getenv("GROQ_API_KEY") or getpass("GROQ_API_KEY (ввод скрыт, Enter для текста без ИИ): ")
    ).strip()
    os.environ.update(BOT_TOKEN=token, GROQ_API_KEY=key)


if __name__ == "__main__":
    load_dotenv()
    print("Тестовая сессия Telegram. После остановки временная база будет удалена.")
    credentials()
    with isolated() as engine:
        bot.run(engine)
