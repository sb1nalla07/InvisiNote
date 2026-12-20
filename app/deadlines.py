"""Russian time expressions. Each matched instant belongs to exactly one role."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app import when

MONTHS = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]
ORDINAL = [
    "первого",
    "второго",
    "третьего",
    "четвёртого",
    "пятого",
    "шестого",
    "седьмого",
    "восьмого",
    "девятого",
    "десятого",
    "одиннадцатого",
    "двенадцатого",
    "тринадцатого",
    "четырнадцатого",
    "пятнадцатого",
    "шестнадцатого",
    "семнадцатого",
    "восемнадцатого",
    "девятнадцатого",
    "двадцатого",
]
ORDINAL += ["двадцать " + day for day in ORDINAL[:9]] + ["тридцатого", "тридцать первого"]
SPOKEN = {word.replace("ё", "е"): i for i, word in enumerate(ORDINAL, 1)}
SPOKEN_DATE = re.compile(
    rf"\b({'|'.join(SPOKEN).replace('четвертого', 'четв[её]ртого')})\s+(?=числа\b|(?:{'|'.join(MONTHS)})\b)",
    re.IGNORECASE,
)
WEEK = ["понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье"]
WEEK_ALT = ["понедельника", "вторника", "среды", "четверга", "пятницы", "субботы", "воскресенья"]
WEEK_TO = ["понедельнику", "вторнику", "среде", "четвергу", "пятнице", "субботе", "воскресенью"]
DATES = (
    r"(?:послезавтра|завтра|сегодня|через\s+\d{1,3}\s+(?:день|дня|дней)"
    r"|\d{1,2}\.\d{1,2}(?:\.\d{4})?"
    rf"|\d{{1,2}}(?:-?го)?\s+(?:{'|'.join(MONTHS)})(?:\s+\d{{4}}(?:\s+года)?)?"
    rf"|\d{{1,2}}(?:-?го)?\s+числа|\d{{1,2}}-го|{'|'.join(WEEK + WEEK_ALT + WEEK_TO)})"
)
CLOCK = r"(?:\d{1,2}:\d{2}|(?:в|к|до)\s+\d{1,2}(?:\s+(?:часа|часов))?(?![.:\d]))"
MARK = r"(?:до|к|не\s+позже|дедлайн(?:\s+сдачи)?|срок(?:\s+сдачи)?|на|в)"
STAMP = re.compile(
    rf"\b(?:(?P<mark>{MARK})\s*[:—-]?\s+)?"
    rf"(?:(?P<day>{DATES})\b(?:[ ,]+(?P<clock>(?:(?:в|к|до)\s+)?\d{{1,2}}:\d{{2}}|{CLOCK}))?"
    rf"|(?P<rel>через\s+(?:\d{{1,3}}\s+)?{when.UNIT})"
    rf"|(?P<time>{CLOCK})(?:\s+(?P<after>{DATES}))?)\b",
    re.IGNORECASE,
)
CUE = re.compile(
    r"\b(напомни(?:ть)?|напоминание|сдать|сдача|дедлайн|срок|закончить|завершить|успеть)\b",
    re.IGNORECASE,
)
BAD_TIME = "Уточни дату и время, например «завтра в 18:00»."
CONFLICT = "Напоминание должно быть раньше срока сдачи. Укажи другое время."
PAST = "Укажи время в будущем."


@dataclass
class Request:
    title: str
    hard: datetime | None = None
    soft: datetime | None = None
    error: str = ""


def calendar_day(raw, today):
    if raw in ("сегодня", "завтра", "послезавтра"):
        return today + timedelta(days=("сегодня", "завтра", "послезавтра").index(raw))
    if raw.startswith("через"):
        days = int(raw.split()[1])
        if not days:
            raise ValueError
        return today + timedelta(days=days)
    if raw in WEEK or raw in WEEK_ALT or raw in WEEK_TO:
        index = (WEEK + WEEK_ALT + WEEK_TO).index(raw) % 7
        return today + timedelta(days=(index - today.weekday()) % 7)
    nums = [int(n) for n in re.findall(r"\d+", raw)]
    day = nums[0]
    if "числа" in raw or raw.endswith("-го"):
        month = today.month + (day < today.day)
        return date(today.year + (month > 12), 1 if month > 12 else month, day)
    if "." in raw:
        month = nums[1]
        year = nums[2] if len(nums) > 2 else None
    else:
        month = next(i for i, m in enumerate(MONTHS, 1) if m in raw)
        year = nums[1] if len(nums) > 1 else None
    if year is None:
        year = today.year + ((month, day) < (today.month, today.day))
    return date(year, month, day)


def instant(match, hard, now, zone):
    loc = now.astimezone(zone)
    if raw := match["rel"]:
        r = when.REL.fullmatch(raw)
        if not r or (not r[1] and r[2] not in ("час", "минуту")):
            raise ValueError
        return now + timedelta(minutes=int(r[1] or "1") * (60 if r[2].startswith("час") else 1))
    raw = match["day"] or match["after"]
    clock = match["clock"] or match["time"]
    day = calendar_day(raw, loc.date()) if raw else loc.date()
    if clock:
        nums = [int(n) for n in re.findall(r"\d+", clock)]
        at = time(nums[0], nums[1] if len(nums) > 1 else 0)
    elif raw.startswith("через") and not hard:
        at = loc.time()
    else:
        at = time(23, 59) if hard else time(10)
    if not raw and at <= loc.time():
        day += timedelta(days=1)
    return when.localize(day, at, zone)


def parse(text, now, tz, *, default_hard=False, known_hard=None):
    text = " ".join(when.normalize(text).split())
    text = SPOKEN_DATE.sub(lambda m: str(SPOKEN[m[1].lower().replace("ё", "е")]) + " ", text)
    text = re.sub(r"\bчерез неделю\b", "через 7 дней", text, flags=re.IGNORECASE)

    text = re.sub(r"\bчерез полчаса\b", "через 30 минут", text, flags=re.IGNORECASE)
    text = re.sub(r"\bчерез полтора часа\b", "через 90 минут", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(до|к) (2[5-9]|3[01])(?=$|[,!])", r"\1 \2 числа", text, flags=re.IGNORECASE)
    text = re.sub(
        r"\b(завтра|сегодня|послезавтра) (утром|днём|днем|вечером)\b",
        lambda m: (
            m[1]
            + " в "
            + {"утром": "09:00", "днём": "14:00", "днем": "14:00", "вечером": "19:00"}[m[2].lower()]
        ),
        text,
        flags=re.IGNORECASE,
    )

    # Spoken hours, including common transcriptions such as "в восемь вечера".
    def hour(m):
        h = when.NUMBERS.get(m[2].lower(), m[2])
        h = int(h)
        if m[3] and 1 <= h <= 12:
            h = h % 12 + (12 if m[3].lower() in ("вечера", "дня") else 0)
        return f"{m[1]} {h:02d}:00"

    text = re.sub(
        rf"\b(в|до|к) (\d{{1,2}}|{'|'.join(when.NUMBERS)})(?: часа| часов)? (утра|вечера|дня|ночи)\b",
        hour,
        text,
        flags=re.IGNORECASE,
    )
    low = text.lower()
    result = Request("")
    if (
        re.search(r"\b(?:вчера|позавчера)\b", low)
        or when.uncertain_clock(low)
        or re.search(r"\b(?:или|либо)\b", low)
        and STAMP.search(low)
    ):
        result.error = BAD_TIME
    if any(m["tail"] for m in when.REL.finditer(low)) or re.search(r"\d\.\d{1,2}\.\d{1,3}\b", low):
        result.error = BAD_TIME
    offset = None
    if known_hard or re.search(r"\bнапом", low):

        def relative(m):
            nonlocal offset
            if offset is not None:
                result.error = BAD_TIME
            n = int(m[1] or "1")
            unit = m[2].lower()
            offset = timedelta(
                minutes=n
                * (1440 if unit.startswith(("дн", "ден")) else 60 if unit.startswith("час") else 1)
            )
            return " "

        text = re.sub(
            r"\bза\s+(?:(\d{1,3})\s+)?(день|дня|дней|час|часа|часов|минуту|минуты|минут)\b(?:\s+до\s+(?:сдачи|дедлайна|срока))?",
            relative,
            text,
            flags=re.IGNORECASE,
        )
        low = text.lower()
    chunks = []
    last = 0
    for m in STAMP.finditer(low):
        before = low[last : m.start()]
        cues = CUE.findall(before)
        cue = cues[-1] if cues else ""
        mark = m["mark"] or ""
        hard = default_hard
        if cue:
            hard = not cue.startswith("напом")
        if "напомни" in before and not re.search(r"напомни.*[,;].*сдать", before):
            hard = False
        if m["rel"] or (m["day"] or "").startswith("через"):
            hard = bool(cue and "напомни" not in before)
        if mark in ("до", "к", "не позже") or mark.startswith(("дедлайн", "срок")):
            hard = True
        if (m["time"] or m["clock"] or "").startswith(("до ", "к ")):
            hard = True
        chunks.append(text[last : m.start()])
        last = m.end()
        key = "hard" if hard else "soft"
        try:
            value = instant(m, hard, now, ZoneInfo(tz))
            if getattr(result, key):
                result.error = BAD_TIME
            elif value <= now:
                result.error = PAST
            else:
                setattr(result, key, value)
        except ValueError, OverflowError, StopIteration:
            result.error = BAD_TIME
    if offset is not None:
        target = result.hard or known_hard
        if target and not result.soft and offset and (target - now) > offset:
            result.soft = target - offset
        else:
            result.error = BAD_TIME
    chunks.append(text[last:])
    title = " ".join(chunks)
    title = re.sub(
        r"\b(?:а\s+|и\s+)?(?:напомни(?:ть)?(?:\s+мне)?|напоминание|дедлайн(?:\s+сдачи)?|срок\s+сдачи)\b",
        " ",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(
        r"^[ ,:—-]*(?:что\s+)?(?:мне\s+)?(?:нужно|надо|необходимо|хочу)\s+",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = " ".join(title.split()).strip(" ,:—-!?.")
    title = re.sub(
        r"[, ]+(?:а |и )?(?:сдать|сдача|срок|до|к|в|нужно|надо)$", "", title, flags=re.IGNORECASE
    )
    title = re.sub(
        r"^(?:да[, ]+)?(?:давай|лучше|перенеси|поставь|тогда)\s*(?:на)?$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    if title.lower() in (
        "сдать",
        "сдача",
        "срок",
        "к",
        "в",
        "до",
        "да",
        "давай",
        "лучше",
        "перенеси",
        "поставь",
        "напомни",
        "тогда",
        "пожалуйста",
    ):
        title = ""
    title = re.sub(r"^(?:про|о|об)\s+", "", title, flags=re.IGNORECASE).strip(" ,.!?")
    result.title = title
    if re.search(
        r"\bчерез\s+(?:\d+|[а-я]+)\s+(?:минут|час|дн|недел)|\b(?:до|к)\s+\d{1,2}\b|\d:\d",
        title,
        re.IGNORECASE,
    ):
        result.error = BAD_TIME
    if result.hard and result.soft and result.soft >= result.hard:
        result.error = CONFLICT
    return result


def automatic(now, hard, lead, tz):
    """Model estimates the necessary head start. Clamp it to available time."""
    window = (hard - now).total_seconds()
    if window < 2:
        raise ValueError(PAST)
    reserve = timedelta(minutes=lead)
    due = hard - reserve
    if due <= now:
        due = now + timedelta(seconds=min(300, max(1, int(window / 5))))
    loc = due.astimezone(ZoneInfo(tz))
    if loc.hour < 8 or loc.hour >= 22:
        evening = loc.replace(hour=21, minute=0, second=0, microsecond=0)
        if loc.hour < 8:
            evening -= timedelta(days=1)
        if evening > now:
            due = evening.astimezone(now.tzinfo)
    return due


def postpone(now, hard, minutes):
    delay = minutes * 60
    if hard:
        window = (hard - now).total_seconds()
        if window < 2:
            raise ValueError(PAST)
        delay = min(delay, int(window / 2))
    return now + timedelta(seconds=delay)


def interval(delta):
    seconds = max(1, round(delta.total_seconds()))
    parts = []
    for unit, forms in [
        (86400, ("день", "дня", "дней")),
        (3600, ("час", "часа", "часов")),
        (60, ("минуту", "минуты", "минут")),
        (1, ("секунду", "секунды", "секунд")),
    ]:
        n, seconds = divmod(seconds, unit)
        if n:
            idx = 2 if 11 <= n % 100 <= 14 else 0 if n % 10 == 1 else 1 if 2 <= n % 10 <= 4 else 2
            parts.append(f"{n} {forms[idx]}")
    return " ".join(parts)
