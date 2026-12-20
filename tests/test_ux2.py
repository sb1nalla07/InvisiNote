"""UX-2. No calls to real Telegram/Groq or configured databases."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from app.ai import UNAVAILABLE, Gateway
from app.dialog import STALE, Dialog
from app.reminders import deliver, reminder_text

NOW = datetime(2026, 12, 20, 17, 0, tzinfo=UTC)
CLOCK = "https://clock.example/clock"
INVALID = "Не удалось распознать задачу. Попробуй ещё раз."
UNCLEAR = "Что именно вы хотите сделать? Напишите задачу конкретнее."


def fake(status, action="", minutes=0, voice=None):
    calls = []

    def respond(request):
        if request.url.path.endswith("/transcriptions"):
            assert voice is not None
            return httpx.Response(200, json={"text": voice})
        body = json.loads(request.content)
        schema = body["response_format"]["json_schema"]["schema"]
        classify = set(schema["required"]) == {"status"}
        assert classify or set(schema["required"]) == {
            "status",
            "action",
            "minutes",
            "lead_minutes",
            "later_minutes",
        }
        assert set(schema["properties"]["status"]["enum"]) == {"invalid", "unclear", "task"}
        assert not schema["additionalProperties"]
        calls.append(json.loads(body["messages"][1]["content"]))
        data = json.dumps(
            {"status": status}
            if classify
            else {
                "status": status,
                "action": action,
                "minutes": minutes,
                "lead_minutes": 180,
                "later_minutes": 10,
            }
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": data}}]})

    return Gateway("test", httpx.MockTransport(respond), demo=False), calls


def clean(db):
    with db.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM tasks").scalar() == 0
        assert c.exec_driver_sql("SELECT count(*) FROM alarms").scalar() == 0
        assert c.exec_driver_sql("SELECT flow FROM chats WHERE owner=22").scalar() == {}


@pytest.mark.parametrize(
    "text",
    [
        "451912735",
        "0 9 2 4",
        "!!!...?",
        "😎🤔",
        "/#@%^/",
        "йцукенгш",
        "qwerty",
        "фывапр",
        "ыыыы",
        "хзплтм",
        "a1b2c3",
        "1234 завтра в 18:00",
        "напомни через минуту #123",
        "абвабвабв",
        "  ",
        "ц%3!9",
    ],
)
def test_local_noise_before_groq_or_zone(db, text):
    api, calls = fake("task", "Открыть файл", 1)
    result = Dialog(db, api, CLOCK).handle(22, text, now=NOW)
    assert result == [{"text": INVALID, "rows": []}]
    assert calls == []
    clean(db)


@pytest.mark.parametrize(
    "text,status,expected",
    [
        ("чайник читать фиолетовый", "invalid", INVALID),
        ("впарам онпокк", "invalid", INVALID),
        ("хочу продолжить то самое", "unclear", UNCLEAR),
    ],
)
@pytest.mark.parametrize("voice", [False, True])
def test_model_rejection_is_final(db, text, status, expected, voice):
    api, calls = fake(status, voice=text)
    d = Dialog(db, api, CLOCK)
    result = d.handle(22, audio=(b"ogg", 2), now=NOW) if voice else d.handle(22, text, now=NOW)
    assert result == [{"text": expected, "rows": []}]
    assert calls == [{"task": text.removeprefix("хочу ")}]
    clean(db)


def test_no_fallback_on_failure_or_missing_production_key(db):
    for api in [
        Gateway(demo=False),
        fake("bad")[0],
        fake("task", "", 0)[0],
        Gateway("test", httpx.MockTransport(lambda r: httpx.Response(429))),
    ]:
        assert (
            Dialog(db, api, CLOCK).handle(22, "Купить подарок завтра в 20:00")[0]["text"]
            == UNAVAILABLE
        )
        clean(db)


def test_exact_start_and_clarification(db):
    d = Dialog(db)
    assert d.handle(22, "/start")[0]["text"] == (
        "Привет! Это InvisiNote — бот для мягкого старта задач.\n\n"
        "Напиши или скажи задачу и её дедлайн. Я напомню, когда пора начать, и предложу сделать первый шаг."
    )
    for t in ("сделать это", "напомни завтра в 18:00", "заняться этим"):
        assert d.handle(22, t)[0]["text"] == UNCLEAR
    clean(db)


def test_semantic_and_time_flow(db):
    api, calls = fake("task", "Открыть расписание.", 3)
    d = Dialog(db, api)
    assert d.handle(22, "@@@")[0]["text"] == INVALID
    saved = d.handle(22, "Купить 2 билета завтра в 18:00", browser_zone="Europe/Moscow", now=NOW)[0]
    assert not saved["rows"] and "записал" in saved["text"]
    card = d.handle(22, "/tasks", now=NOW)[0]
    assert "18:00 21.12.2026" in card["text"]
    assert d.handle(22, button="d:yes:123", now=NOW)[0]["text"] == STALE
    d.handle(22, button=card["rows"][0][0][1], now=NOW)
    assert "обновил" in d.handle(22, "Послезавтра в 10:30", now=NOW)[0]["text"]
    sender = AsyncMock()
    due = datetime(2026, 12, 22, 7, 30, tzinfo=UTC)
    for t, ok in [(due - timedelta(seconds=1), False), (due, True), (due, False)]:
        assert asyncio.run(deliver(db, sender, t)) is ok
    sender.assert_awaited_once()
    assert sender.await_args.args[1]["text"] == (
        "Привет! Напоминаю про твою задачу - Купить 2 билета.\n\n"
        "Давай сделаем первый шаг - открыть расписание. Это займёт у тебя около 3 минут. Удачи!"
    )
    assert calls == [{"task": "Купить 2 билета"}]


@pytest.mark.parametrize("n", range(1, 6))
def test_time_estimate(n):
    label = "1 минуты" if n == 1 else f"{n} минут"
    assert f"открыть файл. Это займёт у тебя около {label}. Удачи!" in reminder_text(
        "Доклад", f"Открыть файл. · {n} мин"
    )
    assert "около" not in reminder_text("Доклад", "Открыть файл")


@pytest.mark.parametrize(
    "task",
    [
        "SQL и Python",
        "К стоматологу",
        "Купить 2 билета",
        "Пробежка",
        "Подготовить отчёт по SQL",
        "Настроить iRacing",
    ],
)
def test_short_tasks_not_discarded_by_local_filter(task):
    api, calls = fake("task", "Открыть календарь", 2)
    assert api.suggest(22, task, True)[1] == "GPT-OSS"
    assert calls == [{"task": task}]


def test_seconds_for_precise_relative_alarm(db):
    d = Dialog(db)
    draft = d.handle(
        22, "Позвонить маме через 2 минуты", now=NOW.replace(second=43), browser_zone="Asia/Tokyo"
    )[0]
    assert "2 минуты" in draft["text"]
    assert "02:02:43 21.12.2026 (Asia/Tokyo)" in d.handle(22, "/tasks", now=NOW)[0]["text"]
