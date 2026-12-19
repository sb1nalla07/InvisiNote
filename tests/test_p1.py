import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app.ai import Gateway
from app.db import query
from app.dialog import STALE, Dialog
from app.reminders import deliver

BASE = datetime(2026, 12, 7, 11, tzinfo=UTC)
DUE = datetime(2026, 12, 12, 17, tzinfo=UTC)


def button(m, name):
    return next(value for row in m["rows"] for key, value in row if key == name)


class User:
    def __init__(self, db, owner=101, api=None):
        self.d = Dialog(db, api)
        self.owner = owner
        self.send("/start")
        self.send("Амстердам")

    def send(self, s="", b="", **kw):
        return self.d.handle(self.owner, s, b, now=BASE, **kw)[-1]

    def tap(self, m, name):
        return self.send(b=button(m, name))

    def add(self, title):
        return self.tap(self.send(title + " через минуту"), "Подтвердить")


def count(db):
    with db.begin() as c:
        return c.exec_driver_sql(
            "SELECT (SELECT count(*) FROM tasks),(SELECT count(*) FROM alarms)"
        ).one()


def test_ac01(db):
    u = User(db)
    assert "12.12.2026" in u.send("Напомни через 5 дней купить подарок")["text"]
    draft = u.send("18:00")
    assert count(db) == (0, 0)
    u.tap(draft, "Изменить шаг")
    updated = u.send("Посмотреть идеи подарков 5 минут")
    assert u.tap(draft, "Подтвердить")["text"] == STALE
    saved = u.tap(updated, "Подтвердить")
    assert "12.12.2026 в 18:00" in saved["text"]
    db.dispose()
    send = AsyncMock()
    for minute, total in [(-1, 0), (0, 1), (1, 1)]:
        asyncio.run(deliver(db, send, DUE + timedelta(minutes=minute)))
        assert send.await_count == total
    owner, m = send.await_args.args
    assert owner == 101 and "купить подарок" in m["text"] and "идеи подарков" in m["text"]
    assert "отмечен" in u.tap(m, "Начал(а)")["text"]
    u.tap(u.send("/tasks"), "Выполнена")
    assert "пока нет" in u.send("/tasks")["text"]


def test_ac02(db, monkeypatch):
    api = Gateway("test")
    u = User(db, api=api)
    monkeypatch.setattr(api, "hear", lambda *_: "Купить подарок завтра")
    monkeypatch.setattr(api, "suggest", lambda *_: ("Посмотреть идеи", "тест"))
    assert "включи /ai" in u.send(audio=(b"ogg", 2))["text"]
    u.send(b="ai:on")
    assert "во сколько" in u.send(audio=(b"ogg", 2))["text"]
    assert count(db) == (0, 0)
    draft = u.send("18:00")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: u.tap(draft, "Подтвердить")["text"], range(2)))
    assert results.count(STALE) == 1
    db.dispose()
    assert u.tap(draft, "Подтвердить")["text"] == STALE
    assert count(db) == (1, 1)


def test_ac03(db):
    a, b = User(db), User(db, 102)
    first = a.add("Подарок")
    second = a.add("Доклад")
    b.add("Музыка")
    for action in ["Начал(а)", "Выполнена", "Удалить", "Перенести", "Не напоминать"]:
        assert b.tap(first, action)["text"] == STALE
    assert a.send(b="t:delete:fake:1")["text"] == STALE
    off = a.tap(first, "Не напоминать")
    data = a.d.handle(101, "/tasks")
    assert len(data) == 2 and "выключено" in data[0]["text"] and "Доклад" in data[1]["text"]
    assert "Музыка" not in str(data) and "Подарок" not in str(b.send("/tasks"))
    send = AsyncMock()
    for _ in range(5):
        asyncio.run(deliver(db, send, DUE))
    assert send.await_count == 2
    assert [x.args[0] for x in send.await_args_list].count(101) == 1
    assert "уже отправлено" in a.send("/tasks")["text"]
    a.tap(off, "Удалить")
    assert count(db) == (2, 2)
    assert "Доклад" in a.send("/tasks")["text"]
    assert a.tap(second, "Выполнена")["text"].startswith("Задача выполнена")


def test_cancel_edit_move(db):
    u = User(db)
    draft = u.send("завтра подарок в 18:00")
    u.tap(draft, "Отменить")
    assert u.tap(draft, "Подтвердить")["text"] == STALE and count(db) == (0, 0)
    task = u.add("Подарок")
    u.tap(task, "Перенести")
    assert "будущие" in u.send("вчера")["text"]
    moved = u.send("через 2 часа")
    assert "14:00" in moved["text"]
    assert u.tap(task, "Удалить")["text"] == STALE
    assert not asyncio.run(deliver(db, AsyncMock(), BASE + timedelta(minutes=2)))
    u.tap(moved, "Удалить")
    assert not asyncio.run(deliver(db, AsyncMock(), DUE))
    assert count(db) == (0, 0)


def test_uncertain_delivery(db):
    u = User(db)
    u.add("Билеты")
    send = AsyncMock(side_effect=TimeoutError)
    for _ in range(3):
        asyncio.run(deliver(db, send, DUE))
    assert send.await_count == 1 and "не подтверждена" in u.send("/tasks")["text"]


def test_foreign_draft_and_same_titles(db):
    a, b = User(db), User(db, 102)
    draft = a.send("Подарок завтра в 19:00")
    assert b.tap(draft, "Подтвердить")["text"] == STALE
    a.tap(draft, "Подтвердить")
    a.add("Подарок")
    assert count(db) == (2, 2)


def test_no_timezone_no_alarm(db):
    u = Dialog(db)
    first = u.handle(1, "Подарок через минуту", msg_id=4)
    assert "пояс" in first[0]["text"]
    assert not u.handle(1, "Подарок через минуту", msg_id=4)
    assert "Черновик" in u.handle(1, "Москва")[0]["text"]
    assert count(db) == (0, 0)


@pytest.mark.parametrize("s", ["неважно", "дело"])
def test_clear_on_cancel(db, s):
    u = User(db)
    u.send(s)
    u.send("/cancel")
    with db.begin() as c:
        assert query(c, "SELECT flow FROM chats").one()["flow"] == {}


def test_move_cleared_after_cancel_alarm(db):
    u = User(db)
    row = u.add("Подарок")
    u.tap(row, "Перенести")
    u.tap(row, "Не напоминать")
    assert "Черновик" in u.send("Напомни через минуту собрать сумку")["text"]


def test_day_clarification_and_separate_signal(db):
    u = User(db)
    assert "какой день" in u.send("В 16:00 собрать сумку")["text"]
    draft = u.send("завтра")
    assert "08.12.2026 в 16:00" in draft["text"]
    u.tap(draft, "Изменить время")
    revised = u.send("послезавтра в 19:00")
    assert "старт · 08.12.2026" in revised["text"] and "09.12.2026 в 19:00" in revised["text"]


def test_expired_before_confirmation(db):
    u = User(db)
    draft = u.send("Забрать ключи через минуту")
    result = u.d.handle(101, button=button(draft, "Подтвердить"), now=BASE + timedelta(minutes=3))[
        0
    ]
    assert "во сколько" in result["text"] and count(db) == (0, 0)


def test_live_scheduler_loop_without_network(db):
    from app.reminders import run

    u = User(db)
    u.add("Билеты")

    async def go():
        fired = asyncio.Event()

        async def capture(uid, out):
            assert uid == 101 and "Билеты" in out["text"]
            fired.set()

        with db.begin() as c:
            c.exec_driver_sql("UPDATE alarms SET due=now()-interval '1 second'")
        worker = asyncio.create_task(run(db, capture))
        try:
            await asyncio.wait_for(fired.wait(), 3)
            for _ in range(100):
                await asyncio.sleep(0.01)
                with db.begin() as c:
                    if c.exec_driver_sql("SELECT state FROM alarms").scalar() == "sent":
                        break
            else:
                pytest.fail("Delivery not recorded")
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(go())


def test_change_signal_day_then_clock(db):
    u = User(db)
    draft = u.send("Купить подарок завтра в 18:00")
    u.tap(draft, "Изменить время")
    question = u.send("послезавтра")
    assert "09.12.2026" in question["text"]
    revised = u.send("19:00")
    saved = u.tap(revised, "Подтвердить")
    assert "старт · 08.12.2026" in saved["text"]
    assert "09.12.2026 в 19:00" in saved["text"]
    send = AsyncMock()
    assert not asyncio.run(deliver(db, send, datetime(2026, 12, 8, 18, tzinfo=UTC)))
    assert asyncio.run(deliver(db, send, datetime(2026, 12, 9, 18, tzinfo=UTC)))
    assert send.await_count == 1


@pytest.mark.parametrize(
    "reply, day", [("Завтра.", "08"), ("Через пять дней.", "12"), ("Через день", "08")]
)
def test_voice_day_preserves_clock(db, monkeypatch, reply, day):
    api = Gateway("test")
    u = User(db, api=api)
    u.send(b="ai:on")
    heard = iter(["Напомни купить подарок в 18:00.", reply])
    monkeypatch.setattr(api, "hear", lambda *_: next(heard))
    monkeypatch.setattr(api, "suggest", lambda *_: ("Посмотреть идеи", "тест"))
    assert "какой день" in u.send(audio=(b"ogg", 3))["text"]
    draft = u.send(audio=(b"ogg", 2))
    assert f"{day}.12.2026 в 18:00" in draft["text"]
    assert count(db) == (0, 0)
