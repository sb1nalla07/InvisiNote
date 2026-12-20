"""Приёмка AC-01–03 из docs/spec.md. Только синтетические данные и временная БД."""

import asyncio
import re
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

from aiohttp.test_utils import TestClient, TestServer

from app.ai import Gateway
from app.db import recover
from app.dialog import ASK, STALE, Dialog
from app.reminders import deliver
from tools.demo import app_for

ZONE = "Europe/Amsterdam"
START = datetime(2026, 12, 7, 12, tzinfo=ZoneInfo(ZONE))
GIFT = "Напомни через 5 дней купить подарок"


def test_ac01_demo_http(db):
    async def run():
        async with TestClient(TestServer(app_for(db))) as client:
            headers = {"Host": "127.0.0.1:8765"}
            page = await client.get("/", headers=headers)
            assert page.status == 200
            headers["X-Session"] = re.search(r"'X-Session':'([^']+)'", await page.text())[1]

            async def turn(**payload):
                response = await client.post(
                    "/turn", headers=headers, json={"deviceZone": ZONE, **payload}
                )
                assert response.status == 200
                return await response.json()

            start = await turn(text="/start")
            assert start["clock"] == "07.12.2026 в 12:00:00"
            assert not start["tasks"] and not start["messages"][0]["rows"]
            saved = await turn(text=GIFT)
            assert saved["messages"] == [
                {"text": "Хорошо, записал. Напомню через 5 дней.", "rows": []}
            ]
            (task,) = saved["tasks"]
            assert task["title"] == "купить подарок" and task["state"] == "waiting"
            assert task["time"] == "12.12.2026 в 12:00:00" and task["hard"] is None
            before = START + timedelta(days=5, seconds=-1)
            assert not await deliver(db, AsyncMock(), before)
            db.dispose()
            recover(db)
            due = await turn(advance="due")
            assert due["clock"] == task["time"]
            (message,) = due["messages"]
            assert "купить подарок" in message["text"] and "около 5 минут" in message["text"]
            assert due["tasks"][0]["state"] == "sent"
            db.dispose()
            recover(db)
            after = await turn(advance="minute")
            assert not after["messages"] and after["tasks"] == due["tasks"]
            done = dict(item for row in message["rows"] for item in row)["Сделал"]
            assert not (await turn(button=done))["tasks"]
            assert (await turn(button=done))["messages"][0]["text"] == STALE

    asyncio.run(run())


def test_ac02_voice_clarification_survives_restart(db):
    api = Gateway("offline")
    api.hear = Mock(return_value="Купить подарок")
    api.plan = Mock(side_effect=Gateway().plan)
    first = Dialog(db, api).handle(71, audio=(b"ogg", 2), msg_id=1, now=START, browser_zone=ZONE)
    assert first[0]["text"] == ASK
    with db.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM tasks").scalar_one() == 0
        assert c.exec_driver_sql("SELECT count(*) FROM alarms").scalar_one() == 0
    db.dispose()
    dialog = Dialog(db, api)
    assert "через 1 час" in dialog.handle(71, "Через час", msg_id=2, now=START)[0]["text"]
    assert Dialog(db, api).handle(71, "Через час", msg_id=2, now=START) == []
    with db.connect() as c:
        row = c.exec_driver_sql(
            "SELECT title, due FROM tasks JOIN alarms ON task=id WHERE owner=71"
        ).one()
        assert tuple(row) == ("Купить подарок", START + timedelta(hours=1))


def test_ac03_two_accounts_after_opening_access(db):
    d = Dialog(db)
    d.handle(71, GIFT, now=START, browser_zone=ZONE)
    d.handle(72, "Напомни через час собрать сумку", now=START, browser_zone=ZONE)
    (card,) = d.handle(71, "/tasks", now=START)
    (other,) = d.handle(72, "/tasks", now=START)
    assert "сумку" not in card["text"] and "подарок" not in other["text"]
    edit, delete = [item[1] for item in card["rows"][0]]
    assert d.handle(72, button=delete, now=START)[0]["text"] == STALE
    d.handle(71, button=edit, now=START)
    d.handle(71, "через 10 минут", now=START)
    (changed,) = d.handle(71, "/tasks", now=START)
    assert "12:10" in changed["text"]
    assert d.handle(71, button=delete, now=START)[0]["text"] == STALE
    d.handle(71, button=changed["rows"][0][1][1], now=START)
    assert d.handle(72, "/tasks", now=START) == [other]
    send = AsyncMock()
    assert not asyncio.run(deliver(db, send, START + timedelta(minutes=10), allowed=set()))
    assert asyncio.run(deliver(db, send, START + timedelta(hours=1), allowed=set()))
    assert not asyncio.run(deliver(db, send, START + timedelta(days=6), allowed=set()))
    send.assert_awaited_once()
    assert send.await_args.args[0] == 72 and "сумку" in send.await_args.args[1]["text"]
