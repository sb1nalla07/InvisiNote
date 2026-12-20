"""One private conversation per Telegram identity. I/O adapters pass trusted owner separately."""

import json
import re
import secrets
from datetime import UTC, date, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from app import db, when
from app.ai import INVALID, UNAVAILABLE, UNCLEAR, Gateway

STALE = "Кнопка устарела или задача недоступна. Открой /tasks."
WELCOME = (
    "Привет! Это InvisiNote — бот для мягкого старта задач.\n\n"
    "Напиши или надиктуй задачу, и я предложу сделать первый шаг на несколько минут. "
    "После подтверждения напомню о нём один раз в выбранное время."
)
TASKS = [[("Мои дела", "tasks")]]
INFO = (
    "Текст задачи и голос обрабатывает ИИ Groq. Не отправляй личные данные. "
    "Бот не хранит аудио. Для обновления времени напиши «Сверить время»."
)
ACTIONS = [
    ("Начал(а)", "begin"),
    ("Выполнена", "done"),
    ("Перенести", "move"),
    ("Не напоминать", "off"),
    ("Удалить", "delete"),
]


def msg(text, rows=None):
    return {"text": text, "rows": rows or []}


def task_buttons(t):
    options = [
        (s, f"t:{k}:{t['id'].hex}:{t['version']}")
        for s, k in ACTIONS
        if not (k == "begin" and t["started"]) and not (k == "off" and t["state"] == "off")
    ]
    return [options[i : i + 2] for i in range(0, len(options), 2)]


def card(t, prefix=""):
    tz = t["zone"]
    state = {
        "waiting": when.show(t["due"], tz) + " · " + tz,
        "off": "выключено",
        "unknown": "доставка не подтверждена",
        "sending": "отправляется",
        "sent": "уже отправлено",
    }[t["state"]]
    started = " · уже начал(а)" if t["started"] else ""
    return msg(
        f"{prefix}{t['title']}{started}\nЖелаемый старт · {when.daystr(t['wanted'])}\nНапоминание · {state}\nПервый шаг · {t['step']}\nИсточник · {t['source']}",
        task_buttons(t),
    )


class Dialog:
    def __init__(self, engine, api=None, clock_url=None):
        self.clock_url = clock_url
        self.engine = engine
        self.api = api or Gateway()

    def handle(
        self,
        owner,
        text="",
        button="",
        now=None,
        audio=None,
        msg_id=0,
        device_data=None,
        browser_zone=None,
    ):
        if not isinstance(owner, int) or owner <= 0:
            raise ValueError("private owner required")
        with self.engine.begin() as c:
            db.query(c, "INSERT INTO chats(owner) VALUES(:u) ON CONFLICT DO NOTHING", u=owner)
            user = dict(db.query(c, "SELECT * FROM chats WHERE owner=:u FOR UPDATE", u=owner).one())
            if msg_id and msg_id <= user["last_msg"]:
                return []
            r = Turn(c, user, now or datetime.now(UTC), self.api, self.clock_url)
            if device_data is not None:
                result = r.sync(device_data)
            else:
                # The local demo already runs in the device browser.
                if browser_zone and (local := when.device_zone(browser_zone)):
                    r.tz = local
                result = r.handle(text.strip(), button, audio)
            if r.synced:
                r.f["_device"] = True
            db.query(
                c,
                """UPDATE chats SET flow=cast(:f as jsonb), zone=:z,last_msg=:mid WHERE owner=:u""",
                u=owner,
                f=json.dumps(r.f, ensure_ascii=False),
                z=r.tz,
                mid=msg_id or user["last_msg"],
            )
            return result if isinstance(result, list) else [result]


class Turn:
    def __init__(self, c, user, now, api, clock_url):
        self.c, self.u, self.now, self.api = c, user["owner"], now, api
        self.tz, self.f = user["zone"], user["flow"]
        # Keep schema 001 and existing alarms intact. Never infer zone from host time.
        self.synced = self.f.pop("_device", False)
        self.clock_url = clock_url
        # A legacy edit prompt must never turn a new message into a manual step.
        if self.f.get("mode") == "edit":
            self.f["mode"] = "preview"
        # Old onboarding prompts have no timestamp or device tag. They cannot
        # safely interpret "in an hour" after a deploy.
        if self.f.get("mode") == "zone" and not (self.f.get("received") or self.f.get("refresh")):
            self.f = {}

    def time_request(self):
        if not self.clock_url:
            return msg(
                "Автоопределение пока недоступно. Укажи часовой пояс устройства текстом, например Europe/Moscow. Отмена — /cancel."
            )
        retry = "sync_tag" in self.f
        tag = secrets.token_hex(8)
        self.f["sync_tag"] = tag
        return dict(
            msg(
                "Нажми «Использовать время устройства». Я запомню часовой пояс для новых дел. Геолокация не нужна."
                + (
                    " Если окно не откроется, напиши пояс текстом, например Europe/Moscow."
                    if retry
                    else ""
                )
            ),
            web_app=f"{self.clock_url}?s={tag}",
        )

    def sync(self, data):
        if not self.clock_url or self.f.get("mode") != "zone":
            return msg("Запрос времени уже закрыт. Чтобы обновить его, напиши «Сверить время».")
        if not isinstance(data, str) or len(data) > 100:
            return self.time_request()
        tag, _, name = data.partition(":")
        if tag != self.f.get("sync_tag"):
            return msg("Это окно уже устарело. Открой последнюю кнопку синхронизации.")
        tz = when.device_zone(name)
        if not tz:
            return self.time_request()
        return self.set_zone(tz)

    def set_zone(self, tz):
        self.tz = tz
        self.synced = bool(self.clock_url)
        old, self.f = self.f, {}
        pending = old.get("pending")
        note = {**msg(f"Время устройства · {tz}"), "remove_keyboard": True}
        if not pending:
            return note
        # Relative dates and durations refer to the original message, even across midnight.
        created = datetime.fromisoformat(old["received"]) if old.get("received") else self.now
        answer = self.new(pending, created, old.get("suggestion"))
        if old.get("sync_tag"):
            return [note, answer]
        return answer

    def handle(self, text, b, audio):
        if b.startswith("t:"):
            return self.task(b)
        if b.startswith("d:"):
            return self.draft_action(b)
        if b == "tasks":
            text = "/tasks"
        elif b:
            return msg(STALE)
        if audio is not None:
            if not self.api.key:
                return msg("Сейчас голос недоступен. Напиши дело текстом.")
            heard = self.api.hear(self.u, *audio)
            if not heard or heard.startswith("/") or "\x00" in heard:
                return msg(INVALID)
            result = self.handle(heard, "", None)
            if isinstance(result, dict) and result["text"] in (INVALID, UNCLEAR, UNAVAILABLE):
                return result
            return [msg("Распознано · " + heard)] + (
                result if isinstance(result, list) else [result]
            )
        if not text or "\x00" in text:
            return msg(INVALID)
        if len(text) > 300:
            return msg("Напиши задачу текстом до 300 символов.")
        cmd = text.split()[0].lower()
        if cmd == "/start":
            if self.f.get("mode") == "change":
                # Returning from an unfinished edit restores the last preview.
                self.f["mode"] = "preview"
                self.f["signal_day"] = (
                    datetime.fromisoformat(self.f["at"])
                    .astimezone(ZoneInfo(self.f["tz"]))
                    .date()
                    .isoformat()
                )
            return msg(WELCOME, TASKS)
        if cmd == "/help":
            return msg(INFO, TASKS)
        if cmd == "/cancel":
            remove = bool(self.f.get("sync_tag"))
            self.f = {}
            answer = msg("Ввод отменён. Сохранённые задачи без изменений.")
            if remove:
                answer["remove_keyboard"] = True
            return answer
        if cmd == "/tasks":
            return [
                card(t)
                for t in db.query(
                    self.c,
                    """SELECT t.*,a.state,a.due FROM tasks t JOIN alarms a ON t.id=a.task WHERE t.owner=:u AND NOT t.done ORDER BY t.created""",
                    u=self.u,
                )
            ] or msg("Активных задач пока нет.")
        if cmd.startswith("/"):
            if not re.fullmatch(r"/[a-z][a-z0-9_]*(?:@\w+)?", cmd):
                return msg(INVALID)
            return msg("Не знаю такой команды. Напиши или надиктуй дело.", TASKS)
        mode = self.f.get("mode")
        if text.casefold() == "сверить время":
            if mode and mode != "zone":
                return msg(
                    "Сначала заверши ввод или нажми /cancel. Сохранённые дела останутся в прежнем часовом поясе."
                )
            if not mode:
                self.f = {"mode": "zone", "refresh": True}
            return self.time_request()
        if mode == "zone":
            if tz := when.zone(text):
                return self.set_zone(tz)
            request = self.time_request()
            if self.f.get("pending"):
                request["text"] = (
                    "Первое дело ждёт синхронизации. Для замены нажми /cancel.\n" + request["text"]
                )
            return request
        if not mode and not self.tz and not self.clock_url and (tz := when.zone(text)):
            return self.set_zone(tz)
        if mode in ("time", "change", "move"):
            return self.time_reply(text)
        if mode == "preview":
            return [
                msg("У тебя уже есть черновик. Чтобы заменить его, нажми «Заново»."),
                self.preview(),
            ]
        return self.new(text)

    def new(self, text, received=None, suggestion=None):
        title = when.task_title(text)
        if not title and not any(c.isalpha() for c in text):
            return msg(INVALID)
        # Decide before asking for the device zone. A sync retry must not spend
        # another model request or change the relative time of the original task.
        if suggestion is None:
            suggestion = self.api.suggest(self.u, title, bool(self.api.key))
        step, source = suggestion
        if not step:
            return msg(source)
        created = received or self.now
        if not self.tz or (self.clock_url and not self.synced):
            self.f = {
                "mode": "zone",
                "pending": text,
                "received": created.isoformat(),
                "suggestion": suggestion,
            }
            return self.time_request()
        _, day, at = when.parse(text, created, self.tz)
        if at and at <= self.now:
            at = None
        self.f = {
            "id": uuid4().hex,
            "title": title,
            "step": step,
            "source": source,
            "tz": self.tz,
            "day": day.isoformat() if day else None,
            "at": at.isoformat() if at else None,
            "mode": "time",
        }
        if clock := when.single_clock(text):
            self.f["clock"] = clock
        return self.preview() if at else self.ask_time()

    def time_reply(self, text):
        f = self.f
        text = when.normalize(text)
        if f.get("clock") and when.DAY.fullmatch(text):
            text += " " + f["clock"]
        base = f.get("signal_day") or f.get("day")
        extra, day, at = when.parse(
            text, self.now, f["tz"], date.fromisoformat(base) if base else None
        )
        if extra:
            if f["mode"] == "move":
                return msg(
                    "Укажи будущие дату и время, например «завтра в 19:00». Отмена — /cancel."
                )
            return self.ask_time()
        if when.CLOCK.search(text):
            f.pop("clock", None)
        if not day:
            if clock := when.single_clock(text):
                f["clock"] = clock
            return self.ask_time()
        f["signal_day"] = day.isoformat()
        f.pop("clock", None)
        if f["mode"] != "move" and not f.get("day"):
            f["day"] = day.isoformat()
        if not at:
            return self.ask_time()
        if f["mode"] == "move":
            return self.task(f["key"], at)
        f["at"] = at.isoformat()
        return self.preview()

    def ask_time(self):
        f = self.f
        if f.get("clock") and not f.get("day"):
            return msg(
                f"На какой день поставить {f['clock']}? Например, завтра. Часовой пояс · {f['tz']}. Отмена — /cancel."
            )
        signal_day = f.get("signal_day") or f.get("day")
        prompt = (
            f"На {when.daystr(signal_day)} во сколько напомнить? Например, 18:00."
            if signal_day
            else "Когда напомнить? Например, завтра в 18:00."
        )
        return msg(
            f"{f.get('title', 'Перенос напоминания')}\n{prompt}\nЧасовой пояс · {f['tz']}. Отмена — /cancel."
        )

    def preview(self):
        f = self.f
        tag = secrets.token_hex(6)
        f.update(mode="preview", tag=tag)
        local = datetime.fromisoformat(f["at"]).astimezone(ZoneInfo(f["tz"]))
        at = local.strftime("%d.%m.%Y в %H:%M:%S" if local.second else "%d.%m.%Y в %H:%M")
        return msg(
            f"Черновик\nЗадача: {f['title']}\n"
            f"Желаемый старт: {when.daystr(f['day'])}\n"
            f"Напомнить: {at} ({f['tz']})",
            [
                [("Подтвердить", "d:yes:" + tag)],
                [("Изменить время", "d:time:" + tag)],
                [("Заново", "d:new:" + tag), ("Отменить", "d:no:" + tag)],
            ],
        )

    def draft_action(self, b):
        f = self.f
        parts = b.split(":")
        if len(parts) != 3 or f.get("mode") != "preview" or parts[2] != f.get("tag"):
            return msg(STALE)
        act = parts[1]
        if act in ("no", "new"):
            self.f = {}
            return msg(
                "Черновик отменён." if act == "no" else "Отправь исправленную задачу целиком."
            )
        if act not in ("yes", "time"):
            return msg(STALE)
        if act == "time" or datetime.fromisoformat(f["at"]) <= self.now:
            f["mode"] = "change"
            return self.ask_time()
        t = db.confirm(self.c, self.u, f)
        self.f = {}
        return card(t, "Сохранено · ")

    def task(self, b, at=None):
        m = re.fullmatch(r"t:(begin|done|move|off|delete):([0-9a-f]{32}):([0-9]{1,9})", b)
        if not m:
            return msg(STALE)
        act, tid, v = m.groups()
        t = db.load_task(self.c, self.u, tid)
        if not t or t["version"] != int(v):
            return msg(STALE)
        if t["state"] == "sending":
            return msg("Идёт отправка. Повтори действие через несколько секунд.")
        args = {"u": self.u, "tid": tid}
        if act == "move" and not at:
            if self.f and self.f.get("key") != b:
                return msg("Сначала заверши ввод или нажми /cancel.")
            self.f = {"mode": "move", "key": b, "tz": t["zone"], "title": t["title"]}
            return msg(
                f"Когда напомнить о деле «{t['title']}»? Например, завтра в 19:00 ({t['zone']}). Старое время действует до ввода нового. Отмена — /cancel."
            )
        if self.f.get("key", "").startswith(f"t:move:{tid}:"):
            self.f = {}
        if act == "delete":
            db.query(self.c, "DELETE FROM tasks WHERE id=:tid AND owner=:u", **args)
            return msg("Задача удалена. Напоминание отменено.")
        db.query(
            self.c,
            """UPDATE tasks SET version=version+1,done=:done,started=started OR :started
      WHERE owner=:u AND id=:tid""",
            **args,
            done=act == "done",
            started=act == "begin",
        )
        if act in ("done", "off"):
            db.query(self.c, "UPDATE alarms SET state='off' WHERE task=:tid", tid=tid)
            if act == "done":
                return msg("Задача выполнена · " + t["title"])
        if act == "move":
            db.query(
                self.c, "UPDATE alarms SET state='waiting',due=:at WHERE task=:tid", tid=tid, at=at
            )
        return card(
            db.load_task(self.c, self.u, tid),
            {"begin": "Старт отмечен · ", "off": "Сигнал отключён · ", "move": "Перенесено · "}[
                act
            ],
        )
