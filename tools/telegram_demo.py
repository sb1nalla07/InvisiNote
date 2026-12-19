"""One real Telegram session on disposable PostgreSQL. No API credentials written to disk."""

import os
from getpass import getpass

from dotenv import load_dotenv

from app import bot
from tools.isolated import isolated

if __name__ == "__main__":
    load_dotenv()
    for name in ("BOT_TOKEN", "GROQ_API_KEY"):
        if not os.getenv(name):
            raw = getpass(f"{name} (ввод скрыт): ").strip()
            if not raw:
                raise SystemExit(
                    "Для этого режима нужны оба ключа. Без них запусти python -m tools.demo"
                )
            os.environ[name] = raw
    with isolated() as engine:
        print(
            "База временная. В Telegram отправь /start, выбери город, затем /ai → Включить ИИ. Остановка Ctrl+C."
        )
        bot.run(engine)
