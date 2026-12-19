from datetime import UTC, datetime

import pytest

from app.when import parse

now = datetime(2026, 12, 7, 11, tzinfo=UTC)


def test_gift():
    title, d, at = parse("Напомни через 5 дней купить подарок", now, "Europe/Amsterdam")
    assert (title, str(d), at) == ("купить подарок", "2026-12-12", None)
    assert parse("18:00", now, "Europe/Amsterdam", d)[2] == datetime(2026, 12, 12, 17, tzinfo=UTC)


@pytest.mark.parametrize(
    "s",
    [
        "завтра в 25:00",
        "сегодня в 09:00",
        "завтра в 10:00 или 11:00",
        "31.02.2027 в 17:00",
        "28.03.2027 в 02:30",
        "31.10.2027 в 02:30",
        "завтра или сегодня в 18:00",
        "через 0 минут",
        "18:00",
    ],
)
def test_uncertain(s):
    assert parse(s, now, "Europe/Amsterdam")[2] is None


def test_voice_words():
    title, d, at = parse("Напомни мне через пять дней купить подарок.", now, "Europe/Amsterdam")
    assert (title, str(d), at) == ("купить подарок", "2026-12-12", None)
    assert parse("Напомни через одну минуту купить подарок", now, "Europe/Amsterdam")[2] is not None


@pytest.mark.parametrize(
    "duration",
    [
        "через час или два",
        "через час с половиной",
        "через минут",
        "через часа",
        "через пять минут или десять минут",
        "через час двадцать минут",
        "через 1 час 30 минут",
        "через пять минут или через десять минут",
    ],
)
def test_unclear_duration(duration):
    title, day, at = parse(f"Напомни {duration} купить подарок.", now, "Europe/Amsterdam")
    assert not at and not day
    assert title == "купить подарок"
