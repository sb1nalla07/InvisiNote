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
    assert welcome["rows"] == [[("Мои дела", "tasks")]]
    assert push(d, button="tasks") == push(d, "/tasks")
    for old in ("z:Москва", "ai:off", "ai:on"):
        assert push(d, button=old)["text"] == STALE
    for cmd in ("/zone", "/ai"):
        assert "Не знаю" in push(d, cmd)["text"]
    assert alarms(db) == []


def test_device_sync_and_draft_survive_tasks_and_restart(db):
    d = Dialog(db, clock_url=URL)
    req = push(d, TASK)
    assert "web_app" in req and TASK not in req["web_app"]
    assert "пока нет" in push(d, button="tasks")["text"]
    push(d, "/start")
    draft = push(d, device_data=request_tag(req) + ":Asia/Kathmandu")
    assert "21.12.2026 в 18:00" in draft["text"] and "Asia/Kathmandu" in draft["text"]
    assert not alarms(db)
    push(d, "/start")
    push(d, button="tasks")
    button = draft["rows"][0][0][1]
    saved = push(d, button=button)
    assert "Сохранено" in saved["text"] and "Asia/Kathmandu" in saved["text"]
    assert push(d, button=button)["text"] == STALE
    assert alarms(db) == [
        (7, "Asia/Kathmandu", datetime(2026, 12, 21, 12, 15, tzinfo=UTC), "waiting")
    ]
    d = Dialog(db, clock_url=URL)
    assert push(d, button="tasks") == push(d, "/tasks")
    assert "купить подарок" in push(d, button="tasks")["text"]
    assert "пока нет" in push(d, owner=8, button="tasks")["text"]
    assert "Черновик" in push(d, TASK)["text"]


def test_old_account_automatic_ai_and_first_voice(db):
    with db.begin() as c:
        c.exec_driver_sql("INSERT INTO chats(owner,zone,ai) VALUES(7,'Europe/Moscow',false)")
    api = Gateway("test")
    api.hear = Mock(return_value=TASK)
    api.suggest = Mock(return_value=("Открыть каталог · 2 мин", "GPT-OSS"))
    d = Dialog(db, api, URL)
    recap, req = d.handle(7, now=NOW, audio=(b"ogg", 2))
    assert TASK in recap["text"]
    api.suggest.assert_called_once_with(7, "купить подарок", True)
    draft = push(d, device_data=request_tag(req) + ":Europe/Amsterdam")
    api.suggest.assert_called_once_with(7, "купить подарок", True)
    assert "GPT-OSS" not in draft["text"] and "Europe/Amsterdam" in draft["text"]
    saved = push(d, button=draft["rows"][0][0][1])["text"]
    assert "Сохранено" in saved and "GPT-OSS" in saved
    before = alarms(db)
    req = push(d, "Сверить время")
    note = push(d, device_data=request_tag(req) + ":Asia/Tokyo")
    assert "Asia/Tokyo" in note["text"]
    assert "Asia/Tokyo" in push(d, TASK)["text"]
    assert alarms(db) == before
    assert "Europe/Amsterdam" in push(d, button="tasks")["text"]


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
    assert "во сколько" in reply["text"]
    assert "Подтвердить" not in str(reply)
    assert not alarms(db)


def test_local_demo_auto_clock(db):
    d = Dialog(db)
    assert "Asia/Almaty" in push(d, TASK, browser_zone="Asia/Almaty")["text"]
    assert "часовой пояс" in push(d, TASK, owner=8, browser_zone="UTC+3")["text"]


def test_legacy_zone_and_cancellation(db):
    d = Dialog(db, clock_url=URL)
    with db.begin() as c:
        c.exec_driver_sql("""INSERT INTO chats(owner,flow) VALUES(7,'{"mode":"zone"}')""")
    assert "web_app" in push(d, TASK)
    push(d, "/cancel")
    assert push(d, button="tasks") == push(d, "/tasks")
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
            item = keyboard().inline_keyboard[0][0]
            assert item.text == "Мои дела"
            await feed(
                2,
                callback_query={
                    "id": "abc",
                    "from": message(1)["from"],
                    "chat_instance": "test",
                    "message": message(2, text="welcome"),
                    "data": item.callback_data,
                },
            )
            assert "пока нет" in bot.send_message.await_args.args[1]
            await feed(3, message=message(3, text="Купить подарок через час"))
            sync = keyboard().keyboard[0][0]
            assert sync.text == "Использовать время устройства"
            tag = request_tag({"web_app": sync.web_app.url})
            data = {"data": tag + ":Europe/Moscow", "button_text": sync.text}
            await feed(4, message=message(4, 8, web_app_data=data))
            assert bot.send_message.await_count == 3
            await feed(5, message=message(5, web_app_data=data))
            assert "Europe/Moscow" in bot.send_message.await_args.args[1]
            assert keyboard().inline_keyboard[0][0].text == "Подтвердить"
            assert bot.send_message.await_args_list[-2].kwargs["reply_markup"].remove_keyboard
            await feed(6, message=message(5, web_app_data=data))
            assert bot.send_message.await_count == 5
            assert not alarms(db)
        finally:
            await bot.session.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "replies", [("18:00", "завтра"), ("завтра", "18:00"), ("17:00", "18:00", "завтра")]
)
def test_split_time_and_move(db, replies):
    d = Dialog(db)
    push(d, "Купить подарок", browser_zone="Europe/Moscow")
    for part in replies:
        draft = push(d, part)
    assert "21.12.2026 в 18:00" in draft["text"]
    saved = push(d, button=draft["rows"][0][0][1])
    previous = alarms(db)
    key = next(value for row in saved["rows"] for label, value in row if label == "Перенести")
    push(d, button=key)
    for part in replies[:-1]:
        push(d, part.replace("18", "19"))
        assert alarms(db) == previous
    moved = push(d, replies[-1].replace("18", "19"))
    assert "Перенесено" in moved["text"] and "21.12.2026 в 19:00" in moved["text"]
    assert alarms(db)[0].due == datetime(2026, 12, 21, 16, tzinfo=UTC)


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
    assert not reply["rows"] and "Когда напомнить" in reply["text"]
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
    assert "портфолио" in draft["text"] and "подарок" not in draft["text"]
    assert "12:05" in draft["text"] and not alarms(db)


def test_restart_cannot_silently_edit_existing_draft(db):
    action = "Изменить время"
    d = Dialog(db)
    original = push(d, TASK, browser_zone="Europe/Moscow")
    key = next(value for row in original["rows"] for label, value in row if label == action)
    push(d, button=key)
    assert push(d, "/start")["rows"] == [[("Мои дела", "tasks")]]
    actual = push(d, "Забрать ключи в 16:00 завтра")
    assert actual["text"] == original["text"]
    assert not alarms(db)
