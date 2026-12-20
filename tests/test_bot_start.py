import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramNotFound
from aiogram.methods import GetMe, GetWebhookInfo

from app import bot
from app.bot import check_telegram
from tools import telegram_demo

TOKEN = "1234:" + "a" * 35
GROQ = "gsk_" + "b" * 40


def inputs(monkeypatch, *values):
    prompts = []
    answers = iter(values)

    def paste(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", paste)
    return prompts


@pytest.mark.parametrize("groq", ["", "  " + GROQ + "  "])
def test_visible_input(monkeypatch, capsys, groq):
    for name in ("BOT_TOKEN", "GROQ_API_KEY"):
        monkeypatch.setenv(name, "")
    prompts = inputs(monkeypatch, "  " + TOKEN + "  ", groq)
    telegram_demo.credentials()
    assert "BOT_TOKEN" in prompts[0] and "GROQ_API_KEY" in prompts[1]
    assert telegram_demo.os.getenv("BOT_TOKEN") == TOKEN
    assert telegram_demo.os.getenv("GROQ_API_KEY") == groq.strip()
    output = str(capsys.readouterr()) + str(prompts)
    assert TOKEN not in output and GROQ not in output


def test_swapped_keys(monkeypatch):
    for name in ("BOT_TOKEN", "GROQ_API_KEY"):
        monkeypatch.setenv(name, "")
    prompts = inputs(monkeypatch, GROQ, "BOT_TOKEN=" + TOKEN, TOKEN, TOKEN, GROQ)
    telegram_demo.credentials()
    assert len(prompts) == 5
    assert telegram_demo.os.getenv("BOT_TOKEN") == TOKEN
    assert telegram_demo.os.getenv("GROQ_API_KEY") == GROQ


@pytest.mark.parametrize("override", [False, True])
def test_saved_secrets_remain_private(monkeypatch, capsys, override):
    monkeypatch.setenv("BOT_TOKEN", TOKEN)
    monkeypatch.setenv("GROQ_API_KEY", GROQ)
    new = "987:" + "x" * 35
    prompts = inputs(monkeypatch, new if override else "", "-" if override else "")
    telegram_demo.credentials()
    output = str(capsys.readouterr()) + str(prompts)
    assert TOKEN not in output and GROQ not in output
    assert telegram_demo.os.getenv("BOT_TOKEN") == (new if override else TOKEN)
    assert telegram_demo.os.getenv("GROQ_API_KEY") == ("" if override else GROQ)


def test_no_token(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "")
    inputs(monkeypatch, "")
    with pytest.raises(SystemExit, match="BotFather"):
        telegram_demo.credentials()


@pytest.mark.parametrize("method", [GetMe(), GetWebhookInfo()])
def test_not_found_message(monkeypatch, method):
    error = TelegramNotFound(method=method, message=TOKEN)
    monkeypatch.setattr(bot, "main", AsyncMock(side_effect=error))
    with pytest.raises(SystemExit, match="TelegramNotFound") as info:
        bot.run()
    message = str(info.value)
    assert TOKEN not in message and "миграции" not in message
    assert ("BOT_TOKEN" in message) == isinstance(method, GetMe)


@pytest.mark.parametrize("hook", ["", "https://example.invalid/test"])
def test_check_telegram(hook):
    bot = AsyncMock()
    bot.me.return_value = SimpleNamespace(username="DemoBot")
    bot.get_webhook_info.return_value = SimpleNamespace(url=hook)
    if hook:
        with pytest.raises(SystemExit, match="webhook"):
            asyncio.run(check_telegram(bot))
    else:
        assert asyncio.run(check_telegram(bot)) == "DemoBot"
    bot.delete_webhook.assert_not_called()
    bot.set_my_commands.assert_not_called()
