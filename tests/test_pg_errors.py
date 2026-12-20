import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app import bot, db, runtime
from tools.isolated import cluster


@pytest.mark.parametrize(
    ("state", "detail", "expected"),
    [
        (None, "failed to resolve host", "PG-HOST"),
        (None, "connection timeout expired", "PG-TIMEOUT"),
        (None, "Connection refused", "PG-PORT"),
        (None, "password authentication failed", "PG-AUTH"),
        (None, "database db does not exist", "PG-NAME"),
        ("42501", "", "PG-RIGHTS"),
        ("25006", "", "PG-READONLY"),
        ("42P01", "", "PG-SCHEMA"),
        ("53300", "", "PG-LIMIT"),
        ("57P03", "", "PG-STARTING"),
        (None, "no pg_hba.conf entry", "PG-ACCESS"),
        (None, "other", "PG-QUERY"),
    ],
)
def test_hint_no_credentials(monkeypatch, capsys, state, detail, expected):
    secret = "never-output-this"
    orig = SimpleNamespace(sqlstate=state, detail=detail + " " + secret)
    error = OperationalError("SELECT " + secret, {}, orig)
    monkeypatch.setattr(bot, "main", AsyncMock(side_effect=error))
    with pytest.raises(SystemExit) as exc:
        bot.run()
    assert expected in str(exc.value)
    assert secret not in str(exc.value) + str(capsys.readouterr())


def test_real_local_connection_errors():
    async def open_cluster(url):
        engine = db.make_engine(url)
        try:
            async with runtime.production(engine, True):
                pytest.fail("unexpected connection")
        finally:
            engine.dispose()

    with cluster() as (engine, _):
        for config, code in [
            ({"database": "missing_test_db"}, "PG-NAME"),
            ({"password": "intentionally-wrong"}, "PG-AUTH"),
            ({"username": "missing_test_role"}, "PG-AUTH"),
        ]:
            with pytest.raises(SQLAlchemyError) as exc:
                asyncio.run(open_cluster(engine.url.set(**config)))
            assert bot.pg_problem(exc.value)[0] == code


def test_db_name_hint(monkeypatch, capsys):
    import secrets

    from psycopg import sql

    password = secrets.token_hex(18)
    with (
        cluster() as (engine, _),
        engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn,
        conn.connection.driver_connection.cursor() as cur,
    ):
        cur.execute(
            sql.SQL("CREATE ROLE demoapp LOGIN NOSUPERUSER PASSWORD {}").format(
                sql.Literal(password)
            )
        )
        url = engine.url.set(database="wrong", username="demoapp", password=password)
        cur.execute("CREATE DATABASE other_owner")
        assert "PG-EMPTY" in bot.database_hint(url)
        cur.execute('CREATE DATABASE "Demo_Test-01" OWNER demoapp')
        for k, v in {
            "DB_HOST": url.host,
            "DB_PORT": str(url.port),
            "DB_NAME": "wrong",
            "DB_USER": url.username,
            "DB_PASSWORD": password,
            "DATABASE_URL": "",
            "BOT_TOKEN": "12:" + "x" * 35,
            "ALLOWED_IDS": "123",
            "RUN_MIGRATIONS": "1",
        }.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(bot, "load_dotenv", lambda: None)
        monkeypatch.setattr(db, "load_dotenv", lambda: None)
        with pytest.raises(SystemExit) as exc:
            bot.run()
        assert str(exc.value) == "PostgreSQL [PG-NAME] [PG-FOUND] DB_NAME=Demo_Test-01"
        logs = capsys.readouterr()
        assert "PG-DIAG-3" in logs.out
        assert password not in str(logs)
        assert cur.execute("SELECT to_regclass('public.alembic_version')").fetchone()[0] is None
        cur.execute("CREATE DATABASE second_demo OWNER demoapp")
        assert "PG-MULTIPLE" in bot.database_hint(url)
        cur.execute("REVOKE CONNECT ON DATABASE postgres FROM PUBLIC")
        assert "PG-LOOKUP" in bot.database_hint(url)
