"""Rehearse deployment against a new local cluster, never a configured database."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app import db, reminders, runtime
from app.dialog import Dialog
from tools.isolated import cluster

START = datetime(2026, 12, 20, 12, tzinfo=UTC)


def add(engine, owner, text):
    dialog = Dialog(engine)
    dialog.handle(owner, "/start", now=START)
    dialog.handle(owner, "Москва", now=START)
    card = dialog.handle(owner, text, now=START)[0]
    assert "Хорошо, записал" in card["text"] and not card["rows"]


def test_settings():
    secret = "demo:percent%/@#?"
    url = db.settings({"DB_HOST": "cnpg-demo-rw", "DB_PASSWORD": secret})
    assert url.password == secret and secret not in str(url)
    assert url.database == "invisinote" and url.username == "invisibot"
    assert url.port == 5432
    old = "postgresql://localhost/example"
    assert db.settings({"DATABASE_URL": old}) == old


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"DB_HOST": "missing-password"},
        {"DB_HOST": "https://example", "DB_PASSWORD": "fake"},
        {"DB_HOST": "example", "DB_PASSWORD": "fake", "DB_PORT": "0"},
        {"DB_HOST": "example", "DATABASE_URL": "another"},
    ],
)
def test_bad_configuration(env):
    with pytest.raises(SystemExit) as exc:
        db.settings(env)
    assert "fake" not in str(exc.value)


def test_one_poller(db):
    async def simulate():
        async with runtime.production(db, False):
            with pytest.raises(SystemExit, match="одну реплику"):
                async with runtime.production(db, False, attempts=1):
                    pytest.fail("another poller started")
        async with runtime.production(db, False):
            pass

    asyncio.run(simulate())


def test_postgres_restart():
    async def simulate(engine, restart):
        with pytest.raises(SystemExit, match="RUN_MIGRATIONS"):
            db.prepare(engine, False)
        async with runtime.production(engine, True):
            add(engine, 101, "Купить подарок через минуту")
            add(engine, 102, "Собрать сумку через 2 минуты")
            add(engine, 103, "Подготовить портфолио через 3 минуты")
            # A send started but Telegram never acknowledged it.
            assert db.claim(engine, START + timedelta(minutes=1))["owner"] == 101
        url = engine.url
        restart()
        fresh = db.make_engine(
            db.settings(
                {
                    "DB_HOST": url.host,
                    "DB_PORT": str(url.port),
                    "DB_PASSWORD": url.password,
                    "DB_USER": url.username,
                    "DB_NAME": url.database,
                }
            )
        )
        send = AsyncMock()
        later = START + timedelta(minutes=5)
        try:
            async with runtime.production(fresh, False):
                db.recover(fresh)
                assert "Собрать сумку" in Dialog(fresh).handle(102, "/tasks")[0]["text"]
                assert await reminders.deliver(fresh, send, later, allowed={101, 102})
                assert not await reminders.deliver(fresh, send, later, allowed={101, 102})
                send.assert_awaited_once()
                assert send.await_args.args[0] == 102
                with fresh.connect() as c:
                    states = (
                        c.exec_driver_sql("SELECT state FROM alarms ORDER BY due").scalars().all()
                    )
                assert states == ["unknown", "sent", "waiting"]
            fresh.dispose()
            async with runtime.production(fresh, True):
                db.recover(fresh)
                assert not await reminders.deliver(fresh, send, later, allowed={101, 102})
                send.assert_awaited_once()
                assert await reminders.deliver(fresh, send, later, allowed={103})
                assert send.await_args.args[0] == 103
        finally:
            fresh.dispose()

    with cluster() as (engine, restart):
        asyncio.run(simulate(engine, restart))


def test_start_with_db_owner_without_superuser(monkeypatch, capsys):
    import secrets
    from types import SimpleNamespace

    from psycopg import sql

    from app import bot

    # Only the disposable cluster receives the synthetic role and database.
    with cluster() as (engine, _):
        password = secrets.token_hex(18) + "@/#"
        with (
            engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c,
            c.connection.driver_connection.cursor() as cur,
        ):
            cur.execute(
                sql.SQL("CREATE ROLE invisibot LOGIN NOSUPERUSER PASSWORD {}").format(
                    sql.Literal(password)
                )
            )
            cur.execute("CREATE DATABASE invisinote OWNER invisibot")
        token = "12:" + "x" * 35
        for key, value in {
            "DB_HOST": engine.url.host,
            "DB_PORT": str(engine.url.port),
            "DB_NAME": "",
            "DB_USER": "",
            "DB_PASSWORD": password,
            "DATABASE_URL": "",
            "BOT_TOKEN": token,
            "GROQ_API_KEY": "",
            "ALLOWED_IDS": "101",
            "CLOCK_ORIGIN": "",
            "RUN_MIGRATIONS": "1",
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(bot, "load_dotenv", lambda: None)
        monkeypatch.setattr(db, "load_dotenv", lambda: None)
        fake = AsyncMock()
        fake.me.return_value = SimpleNamespace(username="DemoBot")
        fake.get_webhook_info.return_value = SimpleNamespace(url="")
        fake.__aenter__.return_value = fake
        monkeypatch.setattr(bot, "Bot", lambda token: fake)

        async def poll(*args, **kwargs):
            await asyncio.sleep(0.05)

        polling = AsyncMock(side_effect=poll)
        monkeypatch.setattr(bot.Dispatcher, "start_polling", polling)
        asyncio.run(bot.main())
        monkeypatch.setenv("RUN_MIGRATIONS", "0")
        asyncio.run(bot.main())
        assert polling.await_count == 2
        commands = fake.set_my_commands.await_args.args[0]
        assert {cmd.command for cmd in commands} == {"start", "tasks", "cancel"}
        assert {cmd.command: cmd.description for cmd in commands}["tasks"] == "Мои задачи"
        output = capsys.readouterr()
        assert "Постоянное хранение включено" in output.out
        assert password not in str(output) and token not in str(output)
