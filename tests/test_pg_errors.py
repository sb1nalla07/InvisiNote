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
