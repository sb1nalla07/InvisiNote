"""Small explicit Russian grammar. All stored instants are UTC."""

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONE = {
    "москва": "Europe/Moscow",
    "амстердам": "Europe/Amsterdam",
    "мск": "Europe/Moscow",
    "екатеринбург": "Asia/Yekaterinburg",
    "новосибирск": "Asia/Novosibirsk",
    "utc": "UTC",
}
DAY = re.compile(
    r"\b(?:через\s+\d{1,3}\s+(?:день|дня|дней)|послезавтра|завтра|сегодня|\d{1,2}\.\d{1,2}\.\d{4})\b",
    re.IGNORECASE,
)
CLOCK = re.compile(r"(?<!\w)(?:в\s+)?(\d{1,2}):(\d{2})\b", re.IGNORECASE)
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
    r"\bчерез\s+("
    + "|".join(NUMBERS)
    + r")(?=\s+(?:день|дня|дней|минуту|минуты|минут|час|часа|часов)\b)",
    re.IGNORECASE,
)


def normalize(text):
    text = re.sub(r"\b(\d{1,3})\s*мин\b\.?", r"\1 минут", text, flags=re.IGNORECASE)
    text = re.sub(r"\bчерез\s+день\b", "через 1 день", text.strip(" ,.!?"), flags=re.IGNORECASE)
    return WORDS.sub(lambda m: "через " + str(NUMBERS[m[1].lower()]), text)


def single_clock(text):
    """Only keep an unambiguous time when we still need the day."""
    text = normalize(text)
    clocks = list(CLOCK.finditer(text))
    if len(clocks) != 1 or DAY.search(text) or REL.search(text) or uncertain_clock(text):
        return None
    h, m = map(int, clocks[0].groups())
    return f"{h:02}:{m:02}" if h < 24 and m < 60 else None


def uncertain_clock(text):
    return re.search(
        r"\d{1,2}:\d{2}(?::\d|\s+(?:или|либо)\s+(?:в\s+)?\d)|\b(?:по москве|по мск|мск|utc|gmt)\b",
        text,
        re.IGNORECASE,
    )


def task_title(text):
    """Extract the same title before device sync and after receiving the timezone."""
    text = normalize(text)
    # A clock with an ambiguous suffix still needs clarification, but the
    # suffix isn't part of the task sent to the model.
    text = re.sub(
        r"(\d{1,2}:\d{2})(?::\d{2}|\s+(?:или|либо)\s+(?:в\s+)?\d{1,2}(?::\d{2})?|\s+(?:по москве|по мск|мск|utc|gmt))\b",
        r"\1",
        text,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"^\s*(напомни(?:\s+мне)?|нужно)\b", "", text, flags=re.IGNORECASE)
    for pat in [DAY, CLOCK, REL]:
        title = pat.sub(" ", title)
    title = " ".join(title.split()).strip(" ,.!—-")
    return title


def parse(text, now, tz, base=None):
    """Return title, desired day, UTC signal. Invalid dates never become a valid alarm."""
    text = normalize(text)
    z = ZoneInfo(tz)
    today = now.astimezone(z).date()
    days = list(DAY.finditer(text))
    clocks = list(CLOCK.finditer(text))
    rel = list(REL.finditer(text))
    title = task_title(text)
    if (
        (clocks and uncertain_clock(text))
        or len(days) > 1
        or len(clocks) > 1
        or (rel and (days or clocks or len(rel) > 1))
    ):
        return title, None, None
    day = base
    try:
        if rel:
            m = rel[0]
            if m["tail"] or (not m[1] and m[2].lower() not in ("час", "минуту")):
                return title, None, None
            minutes = int(m[1] or "1") * (60 if m[2].lower().startswith("час") else 1)
            if not minutes:
                raise ValueError()
            at = now.replace(microsecond=0) + timedelta(minutes=minutes)
            return title, at.astimezone(z).date(), at
        if days:
            s = days[0][0].lower()
            if "." in s:
                day = datetime.strptime(s, "%d.%m.%Y").date()
            else:
                offset = (
                    int(s.split()[1])
                    if s.startswith("через")
                    else {"сегодня": 0, "завтра": 1, "послезавтра": 2}[s]
                )
                day = today + timedelta(days=offset)
        if day and day < today:
            return title, None, None
        if clocks and day:
            m = clocks[0]
            at = localize(day, time(int(m[1]), int(m[2])), z)
            if at > now:
                return title, day, at
    except ValueError, OverflowError:
        pass
    return title, day, None


def show(at, tz):
    return at.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y в %H:%M:%S")


def daystr(s):
    return date.fromisoformat(str(s)).strftime("%d.%m.%Y")
