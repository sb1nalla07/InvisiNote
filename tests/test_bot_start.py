import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bot import check_telegram
from tools import telegram_demo


@pytest.mark.parametrize("groq", ["", "  optional  "])
def test_hidden_keys(monkeypatch, capsys, groq):
    for key in ["BOT_TOKEN", "GROQ_API_KEY"]:
        monkeypatch.setenv(key, "")
    values = iter(["  synthetic  ", groq])
    monkeypatch.setattr(telegram_demo, "getpass", lambda prompt: next(values))
    telegram_demo.credentials()
    assert telegram_demo.os.getenv("BOT_TOKEN") == "synthetic"
    assert telegram_demo.os.getenv("GROQ_API_KEY") == groq.strip()
    assert "synthetic" not in str(capsys.readouterr())


def test_no_token(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "")
    monkeypatch.setattr(telegram_demo, "getpass", lambda prompt: "")
    with pytest.raises(SystemExit, match="BotFather"):
        telegram_demo.credentials()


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
