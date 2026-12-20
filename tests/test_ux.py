"""UX-1. Only synthetic updates, local PostgreSQL and stubbed Telegram/Groq."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from aiogram import Bot
from aiogram.types import Update
from aiohttp.test_utils import TestClient, TestServer

from app.ai import Gateway
from app.bot import build
from app.clock import clock_url, create_app
from app.dialog import STALE, Dialog

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
URL = "https://clock.example/clock"
TASK = "Напомни купить подарок завтра в 18:00"


def request_tag(answer):
    return parse_qs(urlsplit(answer["web_app"]).query)["s"][0]


def push(d, text="", owner=7, now=NOW, **kw):
    return d.handle(owner, text, now=now, **kw)[-1]


def alarms(db):
    with db.connect() as c:
        return c.exec_driver_sql(
            "SELECT owner,zone,due,state FROM tasks JOIN alarms ON task=id ORDER BY owner,due"
        ).all()


def test_start_only_tasks_and_no_old_controls(db):
    d = Dialog(db, Gateway("test"), URL)
    welcome = push(d, "/start productradar")
    assert welcome["text"].startswith("Привет! Это InvisiNote")
    assert "/" not in welcome["text"] and "пояс" not in welcome["text"]
    assert not welcome["rows"]
    for old in ("z:Москва", "ai:off", "ai:on", "tasks", "d:yes:old"):
        assert push(d, button=old)["text"] == STALE
    for cmd in ("/zone", "/ai", "/help", "/id"):
        assert "Не знаю" in push(d, cmd)["text"]
    assert alarms(db) == []


def test_device_sync_and_restart(db):
    d = Dialog(db, clock_url=URL)
    req = push(d, TASK)
    assert TASK not in req["web_app"]
    assert "пока нет" in push(d, "/tasks")["text"]
    saved = push(d, device_data=request_tag(req) + ":Asia/Kathmandu")
    assert saved["remove_keyboard"] and "записал" in saved["text"]
    assert alarms(db) == [
        (7, "Asia/Kathmandu", datetime(2026, 12, 21, 12, 15, tzinfo=UTC), "waiting")
    ]
    d = Dialog(db, clock_url=URL)
    assert "купить подарок" in push(d, "/tasks")["text"]
    assert "пока нет" in push(d, "/tasks", owner=8)["text"]
    assert "записал" in push(d, TASK)["text"]


def test_saved_timezone_works_without_an_extra_button(db):
    with db.begin() as c:
        c.exec_driver_sql("INSERT INTO chats(owner,zone,ai) VALUES(7,'Europe/Moscow',false)")
    api = Gateway("test")
    api.hear = Mock(return_value=TASK)
    api.plan = Mock(
        return_value=(
            {
                "step": "Открыть каталог · 2 мин",
                "source": "GPT-OSS",
                "later_minutes": 30,
                "lead_minutes": 120,
            },
            "GPT-OSS",
        )
    )
    d = Dialog(db, api, URL)
    result = d.handle(7, now=NOW, audio=(b"ogg", 2))
    assert len(result) == 1 and "записал" in result[0]["text"]
    api.plan.assert_called_once_with(7, "купить подарок", classify=False)
    before = alarms(db)
    req = push(d, "Сверить время")
    note = push(d, device_data=request_tag(req) + ":Asia/Tokyo")
    assert "Asia/Tokyo" in note["text"]
    assert alarms(db) == before
    assert "Europe/Moscow" in push(d, "/tasks")["text"]


@pytest.mark.parametrize(
    "bad",
    ["../etc/passwd", "UTC+3", "", "Europe/Invalid", "Europe/Moscow:42", "right/UTC", "a" * 200],
)
def test_bad_clock_no_side_effects(db, bad):
    d = Dialog(db, clock_url=URL)
    first = request_tag(push(d, TASK))
    nxt = push(d, device_data=first + ":" + bad)
    assert "web_app" in nxt
    assert "устарело" in push(d, device_data=first + ":UTC")["text"]
    assert "закрыт" in push(d, owner=2, device_data=request_tag(nxt) + ":UTC")["text"]
    assert push(d, "/cancel")["remove_keyboard"]
    assert "закрыт" in push(d, device_data=request_tag(nxt) + ":UTC")["text"]
    assert not alarms(db)


def test_late_sync_cannot_schedule_expired_time(db):
    d = Dialog(db, clock_url=URL)
    first = request_tag(push(d, "Напомни через минуту написать отчёт"))
    reply = push(d, device_data=first + ":UTC", now=NOW + timedelta(minutes=2))
    assert "будущем" in reply["text"]
    assert "Подтвердить" not in str(reply)
    assert not alarms(db)


def test_local_demo_auto_clock(db):
    d = Dialog(db)
    assert "записал" in push(d, TASK, browser_zone="Asia/Almaty")["text"]
    assert "Asia/Almaty" in push(d, "/tasks")["text"]
    assert "часовой пояс" in push(d, TASK, owner=8, browser_zone="UTC+3")["text"]


def test_legacy_zone_and_cancellation(db):
    d = Dialog(db, clock_url=URL)
    with db.begin() as c:
        c.exec_driver_sql("""INSERT INTO chats(owner,flow) VALUES(7,'{"mode":"zone"}')""")
    assert "web_app" in push(d, TASK)
    push(d, "/cancel")
    assert push(d, button="tasks")["text"] == STALE
    assert not alarms(db)


def test_static_only_clock():
    async def run():
        async with TestClient(TestServer(create_app())) as client:
            response = await client.get("/clock?s=abcdef")
            html = await response.text()
            assert response.status == 200 and "resolvedOptions().timeZone" in html
            assert "app.sendData(" in html and "geolocation" not in html
            assert (await client.get("/.env")).status == 404
            assert (await client.post("/clock")).status == 405

    asyncio.run(run())
    assert clock_url("https://clock.example/") == URL
    assert clock_url("") is None
    for origin in (
        "http://clock.example",
        "https://user@host",
        "https://host/foo",
        "https://host/?x=1",
    ):
        with pytest.raises(SystemExit):
            clock_url(origin)


def test_telegram_keyboard_and_web_app_message(db):
    async def run():
        dp = build(Dialog(db, clock_url=URL), {7})
        bot = Bot("12:" + "x" * 35)
        bot.send_message = AsyncMock()
        bot.session.make_request = AsyncMock(return_value=True)

        def message(i, uid=7, **data):
            return {
                "message_id": i,
                "date": 1780000000,
                "from": {"id": uid, "is_bot": False, "first_name": "Demo"},
                "chat": {"id": uid, "type": "private"},
                **data,
            }

        async def feed(i, **data):
            await dp.feed_update(bot, Update.model_validate({"update_id": i, **data}))

        def keyboard():
            return bot.send_message.await_args.kwargs["reply_markup"]

        try:
            await feed(1, message=message(1, text="/start"))
            assert keyboard() is None
            await feed(2, message=message(2, text="/tasks"))
            assert "пока нет" in bot.send_message.await_args.args[1]
            await feed(3, message=message(3, text="Купить подарок через час"))
            sync = keyboard().keyboard[0][0]
            assert sync.text == "Использовать время устройства"
            tag = request_tag({"web_app": sync.web_app.url})
            data = {"data": tag + ":Europe/Moscow", "button_text": sync.text}
            await feed(4, message=message(4, 8, web_app_data=data))
            assert bot.send_message.await_count == 3
            await feed(5, message=message(5, web_app_data=data))
            assert "записал" in bot.send_message.await_args.args[1]
            assert keyboard().remove_keyboard
            await feed(6, message=message(5, web_app_data=data))
            assert bot.send_message.await_count == 4 and len(alarms(db)) == 1
        finally:
            await bot.session.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "when",
    [
        "завтра в 18:00 или 19",
        "завтра в 18:00:30",
        "завтра в 18:00 по Москве",
        "через 1 час 15 мин",
    ],
)
def test_ambiguous_time_never_confirmable(db, when):
    d = Dialog(db)
    reply = push(d, "Написать отчёт " + when, browser_zone="Europe/Amsterdam")
    assert not reply["rows"] and "записал" not in reply["text"]
    assert not alarms(db)


def test_legacy_unfinished_onboarding_never_retimes_old_text(db):
    with db.begin() as c:
        c.exec_driver_sql(
            """INSERT INTO chats(owner,flow) VALUES(7,'{"mode":"zone","pending":"Купить подарок через минуту"}')"""
        )
    d = Dialog(db, clock_url=URL)
    push(d, "/start")
    tag = request_tag(push(d, "Подготовить портфолио через 5 минут"))
    draft = push(d, device_data=tag + ":UTC")
    assert "записал" in draft["text"]
    assert "портфолио" in push(d, "/tasks")["text"]
    assert alarms(db)[0].due == NOW + timedelta(minutes=5)
