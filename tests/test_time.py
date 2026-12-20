from datetime import UTC, datetime, timedelta

import pytest

from app.deadlines import automatic, interval, parse

NOW = datetime(2026, 12, 7, 11, tzinfo=UTC)
ZONE = "Europe/Amsterdam"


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
        "вчера в 12:00",
        "через час или два",
        "через час с половиной",
        "через минут",
        "через часа",
        "через пять минут или десять минут",
        "через час двадцать минут",
        "через 1 час 30 минут",
        "через пять минут или через десять минут",
        "через 0 дней",
        "до 09.12.2026, напомни 10.12.2026",
    ],
)
def test_uncertain(s):
    assert parse(f"Напомни {s} купить подарок.", NOW, ZONE).error


@pytest.mark.parametrize(
    "text, title, hard, soft",
    [
        ("Напомни через 5 дней купить подарок", "купить подарок", None, (12, 11, 0)),
        ("Напомни мне через пять дней купить подарок.", "купить подарок", None, (12, 11, 0)),
        ("Напомни через одну минуту купить подарок", "купить подарок", None, (7, 11, 1)),
        ("Мне нужно сделать презентацию до 12 декабря", "сделать презентацию", (12, 22, 59), None),
        ("Сдать 12 числа отчёт", "Сдать отчёт", (12, 22, 59), None),
        ("Сдать отчёт в пятницу в 12 часов", "Сдать отчёт", (11, 11, 0), None),
        ("Купить подарок в восемь часов вечера", "Купить подарок", None, (7, 19, 0)),
        ("Сдать отчёт до 12-го, напомни за два дня", "Сдать отчёт", (12, 22, 59), (10, 22, 59)),
        (
            "Сдать отчёт до 12.12 в 16:00 и напомни через два часа",
            "Сдать отчёт",
            (12, 15, 0),
            (7, 13, 0),
        ),
        ("Напомни через 2 часа сдать отчёт до 12 декабря", "сдать отчёт", (12, 22, 59), (7, 13, 0)),
        ("Сдать проект к среде, напомни завтра", "Сдать проект", (9, 22, 59), (8, 9, 0)),
        ("Напомни завтра в 9 утра купить подарок", "купить подарок", None, (8, 8, 0)),
        ("Сдать проект завтра к 18:30", "Сдать проект", (8, 17, 30), None),
        ("Напомни купить подарок в 10:00", "купить подарок", None, (8, 9, 0)),
    ],
)
def test_roles(text, title, hard, soft):
    req = parse(text, NOW, ZONE)
    assert req.title == title and not req.error
    assert req.soft == (datetime(2026, 12, *soft, tzinfo=UTC) if soft else None)
    assert req.hard == (datetime(2026, 12, *hard, tzinfo=UTC) if hard else None)


def test_bounds():
    hard = NOW + timedelta(seconds=30)
    assert NOW < automatic(NOW, hard, 300, ZONE) < hard
    assert interval(timedelta(days=21, hours=12, minutes=2)) == "21 день 12 часов 2 минуты"


@pytest.mark.parametrize(
    "word, day",
    [
        ("двадцать пятого", 25),
        ("двадцать четвёртого", 24),
        ("тридцать первого", 31),
        ("одиннадцатого", 11),
    ],
)
def test_spoken_deadline(word, day):
    result = parse(f"Сдать проект {word} декабря, напомни через полчаса", NOW, ZONE)
    assert not result.error and result.hard.day == day and result.title == "Сдать проект"
    assert result.soft == NOW + timedelta(minutes=30)
