"""UX-3: automatic creation and reminder controls, using real temporary PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app.dialog import STALE, Dialog
from app.reminders import deliver

NOW = datetime(2026, 12, 20, 10, tzinfo=UTC)
MIN = timedelta(minutes=1)
HARD = "Мне нужно сделать презентацию до 25 декабря в 18:00"
SOFT = "Напомни через минуту купить подарок"


def push(d, text="", at=NOW, uid=7, **kw):
    return d.handle(uid, text, now=at, browser_zone="Europe/Moscow", **kw)[-1]


def tasks(db):
    with db.connect() as c:
        return c.exec_driver_sql(
            "SELECT t.*,a.state,a.due FROM tasks t JOIN alarms a ON t.id=a.task ORDER BY due"
        ).all()


def options(m):
    return dict(item for row in m["rows"] for item in row)


def fire(db, at=NOW + MIN):
    send = AsyncMock()
    assert asyncio.run(deliver(db, send, at))
    send.assert_awaited_once()
    return send.await_args.args[1]


def test_ac01(db):
    d = Dialog(db)
    result = push(d, SOFT)
    assert result == {"text": "Хорошо, записал. Напомню через 1 минуту.", "rows": []}
    (t,) = tasks(db)
    assert t.hard_due is None and t.due == NOW + MIN and t.title == "купить подарок"
    assert not asyncio.run(deliver(db, AsyncMock(), NOW))
    db.dispose()
    note = fire(db)
    assert note["text"] == (
        "Привет! Напоминаю про твою задачу - купить подарок.\n\n"
        "Давай сделаем первый шаг - посмотреть две идеи подарков. Это займёт у тебя около 5 минут. Удачи!"
    )
    assert list(options(note)) == ["Сделал", "Позже", "Разбей ещё", "Удалить"]
    assert not asyncio.run(deliver(db, AsyncMock(), NOW + MIN * 2))
    assert not tasks(db)[0].done
    key = options(note)["Сделал"]
    assert (
        push(d, button=key)["text"]
        == "Поздравляю! Надеюсь, мой микро-шаг тебе помог. Жду следующих задач."
    )
    assert push(d, button=key)["text"] == STALE
    assert "пока нет" in push(d, "/tasks")["text"]


def test_ac02_replayed_concurrent_message(db):
    d = Dialog(db)

    def submit(_):
        return d.handle(7, SOFT, now=NOW, browser_zone="UTC", msg_id=10)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, range(2)))
    assert sum(map(len, results)) == 1 and len(tasks(db)) == 1
    assert not submit(3)
    push(d, SOFT, msg_id=11)
    assert len(tasks(db)) == 2


def test_ac03(db):
    d = Dialog(db)
    push(d, SOFT)
    push(d, HARD, uid=8)
    card = push(d, "/tasks")
    assert list(options(card)) == ["Изменить", "Удалить"]
    assert card["text"] == "купить подарок.\n\nНапоминание в 13:01 20.12.2026 (Europe/Moscow)."
    assert "подарок" not in push(d, "/tasks", uid=8)["text"]
    for key in options(card).values():
        assert push(d, button=key, uid=8)["text"] == STALE
    note = fire(db)
    for key in options(note).values():
        assert push(d, button=key, uid=8)["text"] == STALE
    assert push(d, button=options(note)["Удалить"])["text"] == "Задача удалена."
    assert len(tasks(db)) == 1 and tasks(db)[0].owner == 8


def test_hard_only(db):
    d = Dialog(db)
    assert push(d, HARD) == {
        "text": "Хорошо, записал. Напомню через 3 дня 5 часов. Хочешь, я поставлю другое время напоминания?",
        "rows": [],
    }
    (t,) = tasks(db)
    assert t.hard_due == datetime(2026, 12, 25, 15, tzinfo=UTC)
    assert t.due == t.hard_due - timedelta(minutes=t.lead_minutes)
    assert t.automatic
    push(d, "Нет, спасибо")
    assert tasks(db) == [t]
    assert not asyncio.run(deliver(db, AsyncMock(), t.due - MIN))
    assert "сделать презентацию" in fire(db, t.due)["text"]


def test_override_and_new_task(db):
    d = Dialog(db)
    push(d, HARD)
    before = tasks(db)[0]
    assert "раньше" in push(d, "26 декабря")["text"]
    assert tasks(db)[0] == before
    assert "2 часа" in push(d, "да, через 2 часа")["text"]
    (changed,) = tasks(db)
    assert (
        changed.due == NOW + 120 * MIN
        and changed.hard_due == before.hard_due
        and not changed.automatic
    )
    push(d, HARD)
    push(d, SOFT)
    assert len(tasks(db)) == 3


def test_missing(db):
    d = Dialog(db)
    assert (
        push(d, "Купить подарок")["text"]
        == "Задачу принял. Когда ты хочешь, чтобы я напомнил тебе?"
    )
    assert not tasks(db)
    assert not asyncio.run(deliver(db, AsyncMock(), NOW + timedelta(days=365)))
    assert "пока нет" in push(d, "/tasks")["text"]
    assert "записал" in push(d, "через два часа")["text"]
    (t,) = tasks(db)
    assert t.title == "Купить подарок" and t.due == NOW + 120 * MIN


@pytest.mark.parametrize("reply", ["нет", "/cancel", "/start"])
def test_clear_on_cancel(db, reply):
    d = Dialog(db)
    push(d, "Купить подарок")
    push(d, reply)
    push(d, "через 2 часа")
    assert not tasks(db)


def test_later_default_and_override(db):
    d = Dialog(db)
    push(d, SOFT)
    key = options(fire(db))["Позже"]
    assert push(d, button=key, at=NOW + MIN)["text"] == "Когда тебе напомнить в следующий раз?"
    assert push(d, button=key, at=NOW + MIN)["text"] == STALE
    (t,) = tasks(db)
    assert t.due == NOW + MIN * (1 + t.later_minutes)
    db.dispose()
    second = fire(db, t.due)
    push(d, button=options(second)["Позже"], at=t.due)
    push(d, "через 10 минут", at=t.due)
    assert tasks(db)[0].due == t.due + 10 * MIN
    fire(db, t.due + 10 * MIN)
    assert not asyncio.run(deliver(db, AsyncMock(), t.due + 60 * MIN))


def test_later_respects_hard_limit(db):
    d = Dialog(db)
    push(d, "Сдать отчёт до 13:10, напомни через минуту")
    (original,) = tasks(db)
    note = fire(db)
    push(d, button=options(note)["Позже"], at=NOW + MIN)
    (new,) = tasks(db)
    assert NOW + MIN < new.due < original.hard_due
    assert "раньше" in push(d, "через 10 минут", at=NOW + MIN)["text"]
    assert tasks(db)[0] == new
    assert not asyncio.run(deliver(db, AsyncMock(), original.hard_due))
    assert tasks(db)[0].state == "off"


def test_split(db):
    d = Dialog(db)
    push(d, SOFT)
    note = fire(db)
    smaller = push(d, button=options(note)["Разбей ещё"])
    assert smaller["text"].startswith("Хорошо, тогда давай поступим по-другому. Предлагаю ")
    assert "Займёт около 1 минуты." in smaller["text"]
    assert tasks(db)[0].state == "sent"
    assert push(d, button=options(note)["Удалить"])["text"] == STALE
    assert "Поздравляю" in push(d, button=options(smaller)["Сделал"])["text"]


def test_edit_delete(db):
    d = Dialog(db)
    push(d, SOFT)
    card = push(d, "/tasks")
    assert (
        push(d, button=options(card)["Изменить"])["text"]
        == "Напиши или скажи новое название задачи или дедлайн"
    )
    assert "Не удалось" in push(d, "123444")["text"]
    assert push(d, "Собрать сумку")["text"] == "Хорошо, информацию о задаче обновил"
    (t,) = tasks(db)
    assert t.due == NOW + MIN and t.title == "Собрать сумку" and "сумку" in t.step
    assert push(d, button=options(card)["Удалить"])["text"] == STALE
    push(d, button=options(push(d, "/tasks"))["Изменить"])
    push(d, "до 27 декабря")
    assert tasks(db)[0].hard_due == datetime(2026, 12, 27, 20, 59, tzinfo=UTC)
    push(d, button=options(push(d, "/tasks"))["Изменить"])
    push(d, "Напомни завтра в 11:00")
    assert tasks(db)[0].due == NOW + timedelta(hours=22)
    assert push(d, button=options(push(d, "/tasks"))["Удалить"])["text"] == "Задача удалена."
    assert not tasks(db)
    assert not asyncio.run(deliver(db, AsyncMock(), NOW + timedelta(days=10)))


def test_uncertain_delivery(db):
    d = Dialog(db)
    push(d, SOFT)
    send = AsyncMock(side_effect=TimeoutError)
    for _ in range(3):
        asyncio.run(deliver(db, send, NOW + MIN))
    assert send.await_count == 1 and tasks(db)[0].state == "unknown"


def test_recover_conflict(db):
    d = Dialog(db)
    reply = push(d, "Сдать отчёт до 25 декабря, напомни 26 декабря")
    assert "раньше" in reply["text"] and not tasks(db)
    push(d, "через час")
    assert tasks(db)[0].hard_due == datetime(2026, 12, 25, 20, 59, tzinfo=UTC)


def test_live_scheduler_loop_without_network(db):
    from app.reminders import run

    u = Dialog(db)
    u.handle(1, "Билеты через минуту", browser_zone="UTC")

    async def go():
        fired = asyncio.Event()

        async def capture(uid, out):
            assert uid == 1 and "Билеты" in out["text"]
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


def test_expiry_and_missing_voice(db):
    from unittest.mock import Mock

    from app.ai import Gateway

    api = Gateway("test")
    api.hear = Mock(return_value="Купить подарок")
    api.plan = Mock(return_value=({}, "GPT-OSS"))
    d = Dialog(db, api)
    assert "Когда ты хочешь" in push(d, audio=(b"ogg", 1))["text"]
    api.plan.assert_called_once_with(7, "Купить подарок", classify=True)
    push(d, "завтра", at=NOW + timedelta(hours=25))
    assert not tasks(db)


def test_relative_offer_and_missing_clock(db):
    d = Dialog(db, clock_url="https://clock.example/clock")
    assert "Когда ты хочешь" in d.handle(7, "Купить подарок", now=NOW)[0]["text"]
    req = d.handle(7, "до 25 декабря", now=NOW)[0]
    tag = req["web_app"].split("?s=")[1]
    result = d.handle(7, device_data=tag + ":Europe/Moscow", now=NOW)[0]
    assert "Хочешь" in result["text"]
    push(d, "за два дня до сдачи")
    (t,) = tasks(db)
    assert not t.automatic and t.hard_due - t.due == timedelta(days=2)


def test_model_plans_voice_edit_split_and_later(db):
    import json

    import httpx

    from app.ai import Gateway

    spoken = iter([HARD, "Подготовить большой доклад", "через 5 минут"])
    calls = []

    def respond(request):
        if request.url.path.endswith("/transcriptions"):
            return httpx.Response(200, json={"text": next(spoken)})
        payload = json.loads(json.loads(request.content)["messages"][1]["content"])
        calls.append(payload)
        n = len(calls)
        content = {
            "status": "task",
            "lead_minutes": 60 * n,
            "later_minutes": 16,
            "action": ["Выбрать тему", "Набросать тезис", "Открыть файл"][n - 1],
            "minutes": 4 - n,
        }
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(content)}}]}
        )

    d = Dialog(db, Gateway("test", httpx.MockTransport(respond), demo=False))
    voice = (b"test", 3)
    push(d, audio=voice)
    (initial,) = tasks(db)
    assert initial.hard_due - initial.due == 60 * MIN
    push(d, button=options(push(d, "/tasks"))["Изменить"])
    assert "обновил" in push(d, audio=voice)["text"]
    (t,) = tasks(db)
    assert t.hard_due == initial.hard_due and t.hard_due - t.due == 120 * MIN
    note = fire(db, t.due)
    reply = push(d, button=options(note)["Разбей ещё"], at=t.due)
    assert (
        reply["text"]
        == "Хорошо, тогда давай поступим по-другому. Предлагаю открыть файл. Займёт около 1 минуты."
    )
    assert calls == [
        {"task": "сделать презентацию"},
        {"task": "Подготовить большой доклад"},
        {"task": "Подготовить большой доклад", "previous": "Набросать тезис · 2 мин"},
    ]
    push(d, button=options(reply)["Позже"], at=t.due)
    assert tasks(db)[0].due == t.due + 16 * MIN
    push(d, audio=voice, at=t.due)
    assert tasks(db)[0].due == t.due + 5 * MIN
    assert len(calls) == 3


def test_explicit_alarm_survives_deadline_change(db):
    d = Dialog(db)
    push(d, "Сдать отчёт до 25 декабря, напомни завтра в 11:00")
    (before,) = tasks(db)
    push(d, button=options(push(d, "/tasks"))["Изменить"])
    push(d, "Дедлайн 26 декабря")
    (after,) = tasks(db)
    assert after.hard_due == before.hard_due + timedelta(days=1)
    assert before.due == after.due and not after.automatic
