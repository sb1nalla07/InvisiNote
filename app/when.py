"""Small explicit Russian grammar. All stored instants are UTC."""

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONE = {
    "москва": "Europe/Moscow",
    "амстердам": "Europe/Amsterdam",
    "мск": "Europe/Moscow",
    "екатеринбург": "Asia/Yekaterinburg",
    "новосибирск": "Asia/Novosibirsk",
    "utc": "UTC",
}
UNIT = r"(?:минуту|минуты|минут|час|часа|часов)\b"
# Never take just the first duration of a choice or compound interval.
NUMBER = (
    r"(?:\d{1,3}|один|одну|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|"
    r"\w+надцать|двадцать|тридцать|сорок|пятьдесят|полтор[аы])"
)
REL = re.compile(
    rf"\bчерез\s+(?:(\d{{1,3}})\s+)?({UNIT})"
    rf"(?P<tail>,?\s+(?:(?:или|либо)\s+(?:через\s+)?{NUMBER}(?:\s+{UNIT})?\b"
    rf"|(?:и\s+)?{NUMBER}\s+{UNIT}|с половиной\b))?",
    re.IGNORECASE,
)


def zone(text):
    name = ZONE.get(text.casefold(), text)
    try:
        if len(name) <= 64 and ("/" in name or name == "UTC"):
            return ZoneInfo(name).key
    except ValueError, ZoneInfoNotFoundError:
        pass
    return None


def device_zone(value):
    """Accept an IANA name only. Never accept a raw offset or a filesystem path."""
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_+/-]{1,64}", value):
        return None
    if value.startswith(("right/", "posix/")):
        return None
    return zone(value)


def localize(day, clock, z):
    raw = datetime.combine(day, clock)
    options = set()
    for fold in [0, 1]:
        utc = raw.replace(tzinfo=z, fold=fold).astimezone(UTC)
        if utc.astimezone(z).replace(tzinfo=None) == raw:
            options.add(utc)
    if len(options) != 1:
        raise ValueError("ambiguous time")
    return options.pop()


NUMBERS = {
    "один": 1,
    "одну": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
}
WORDS = re.compile(
    r"\b(через|за)\s+("
    + "|".join(NUMBERS)
    + r")(?=\s+(?:день|дня|дней|минуту|минуты|минут|час|часа|часов)\b)",
    re.IGNORECASE,
)


def normalize(text):
    text = re.sub(r"\b(\d{1,3})\s*мин\b\.?", r"\1 минут", text, flags=re.IGNORECASE)
    text = re.sub(r"\bчерез\s+день\b", "через 1 день", text.strip(" ,.!?"), flags=re.IGNORECASE)
    return WORDS.sub(lambda m: m[1] + " " + str(NUMBERS[m[2].lower()]), text)


def uncertain_clock(text):
    return re.search(
        r"\d{1,2}:\d{2}(?::\d|\s+(?:или|либо)\s+(?:в\s+)?\d)|\b(?:по москве|по мск|мск|utc|gmt)\b",
        text,
        re.IGNORECASE,
    )


def show(at, tz):
    return at.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y в %H:%M:%S")
