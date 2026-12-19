"""One private conversation per Telegram identity. I/O adapters pass trusted owner separately."""

import json
import re
import secrets
from datetime import UTC, date, datetime
from uuid import uuid4

from app import db, when
from app.ai import Gateway

STALE = "Кнопка устарела или задача недоступна. Открой /tasks."
ZONES = [
    [("Москва", "z:Москва"), ("Амстердам", "z:Амстердам")],
    [("UTC", "z:UTC"), ("Екатеринбург", "z:Екатеринбург")],
]
ZONE_TEXT = "Какой у тебя часовой пояс? Выбери город или напиши зону, например Asia/Almaty."
HELP = "Отправь личное дело, например «Напомни через 5 дней купить подарок». Сигнал включится только после подтверждения.\n\n/tasks — мои дела   /cancel — отменить ввод\n/zone — часовой пояс   /ai — текст и голос через Groq"
INFO = "Для подсказок в Groq передаётся название задачи, для распознавания — голос. Используй вымышленные примеры без личных данных. Аудио бот не сохраняет. Режим можно отключить через /ai."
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
    def __init__(self, engine, api=None):
        self.engine = engine
        self.api = api or Gateway()

    def handle(self, owner, text="", button="", now=None, audio=None, msg_id=0):
        if not isinstance(owner, int) or owner <= 0:
            raise ValueError("private owner required")
        with self.engine.begin() as c:
            db.query(c, "INSERT INTO chats(owner) VALUES(:u) ON CONFLICT DO NOTHING", u=owner)
            user = dict(db.query(c, "SELECT * FROM chats WHERE owner=:u FOR UPDATE", u=owner).one())
            if msg_id and msg_id <= user["last_msg"]:
                return []
            r = Turn(c, user, now or datetime.now(UTC), self.api)
            result = r.handle(text.strip(), button, audio)
            db.query(
                c,
                """UPDATE chats SET flow=cast(:f as jsonb), zone=:z,ai=:a,last_msg=:mid WHERE owner=:u""",
                u=owner,
                f=json.dumps(r.f, ensure_ascii=False),
                z=r.tz,
                a=r.ai,
                mid=msg_id or user["last_msg"],
            )
            return result if isinstance(result, list) else [result]


class Turn:
    def __init__(self, c, user, now, api):
        self.c, self.u, self.now, self.api = c, user["owner"], now, api
        self.ai, self.tz, self.f = user["ai"], user["zone"], user["flow"]

    def handle(self, text, b, audio):
        if b.startswith("t:"):
            return self.task(b)
        if b.startswith("d:"):
            return self.draft_action(b)
        if b in ("ai:on", "ai:off"):
            self.ai = b == "ai:on" and bool(self.api.key)
            return msg(
                "ИИ включён. Отправь дело текстом или голосом до 30 секунд."
                if self.ai
                else "Режим без ИИ. Задачи принимаю текстом."
            )
        if b.startswith("z:"):
            if self.f.get("mode") != "zone":
                return msg(STALE)
            text = b[2:]
        elif b:
            return msg(STALE)
        if audio is not None:
            if not self.ai or not self.api.key:
                return msg("Для голоса включи /ai или напиши задачу текстом.")
            heard = self.api.hear(self.u, *audio)
            if not heard or heard.startswith("/") or not self.tz:
                return msg(
                    "Не удалось разобрать голос. Проверь /zone и повтори или напиши текстом. Новых сигналов нет."
                )
            result = self.handle(heard, "", None)
            return [msg("Распознано · " + heard)] + (
                result if isinstance(result, list) else [result]
            )
        if not text or len(text) > 300 or "\x00" in text:
            return msg("Напиши задачу текстом до 300 символов.")
        cmd = text.split()[0].lower()
        if cmd in ("/start", "/zone"):
            self.f = {"mode": "zone"}
            return msg(
                ("InvisiNote\n" + HELP + "\n\n" if cmd == "/start" else "") + ZONE_TEXT, ZONES
            )
        if cmd == "/ai":
            if not self.api.key:
                return msg("Ключ Groq не задан. Доступны текстовый ввод и шаблоны.")
            return msg(INFO, [[("Включить ИИ", "ai:on"), ("Без ИИ", "ai:off")]])
        if cmd == "/cancel":
            self.f = {}
            return msg("Ввод отменён. Сохранённые задачи без изменений.")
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
            return msg(HELP)
        mode = self.f.get("mode")
        if mode == "zone":
            tz = when.zone(text)
            if not tz:
                if not self.f.get("pending") and " " in text:
                    self.f["pending"] = text
                return msg(ZONE_TEXT, ZONES)
            self.tz = tz
            pending = self.f.get("pending")
            self.f = {}
            if pending:
                return self.new(pending)
            return msg(
                f"Часовой пояс · {tz}\nОтправь дело. Можно указать «завтра в 18:00» или «через минуту».\n"
                + (
                    "ИИ включён."
                    if self.ai
                    else "Сейчас используются шаблоны. Для ИИ и голоса — /ai."
                )
            )
        if not self.tz:
            self.f = {"mode": "zone", "pending": text}
            return msg(ZONE_TEXT, ZONES)
        if mode == "move":
            extra, _, at = when.parse(text, self.now, self.f["tz"])
            if extra or not at:
                return msg(
                    "Укажи будущие дату и время, например «завтра в 19:00». Отмена — /cancel."
                )
            return self.task(self.f["key"], at)
        if mode == "edit":
            self.f.update(step=text, source="вручную")
            return self.preview()
        if mode in ("time", "change"):
            f = self.f
            text = when.normalize(text)
            if f.get("clock") and when.DAY.fullmatch(text):
                text += " " + f["clock"]
            # The desired start and the day of the reminder can differ.
            base = f.get("signal_day") or f.get("day")
            extra, day, at = when.parse(
                text, self.now, f["tz"], date.fromisoformat(base) if base else None
            )
            if extra or not day:
                return self.ask_time()
            f["signal_day"] = day.isoformat()
            if not f.get("day"):
                f["day"] = day.isoformat()
            if not at:
                return self.ask_time()
            f.pop("clock", None)
            f["at"] = at.isoformat()
            return self.preview()
        if mode == "preview":
            return msg("Есть черновик. Подтверди его или отмени через /cancel.")
        return self.new(text)

    def new(self, text):
        title, day, at = when.parse(text, self.now, self.tz)
        step, source = self.api.suggest(self.u, title, self.ai)
        if not step:
            return msg(source)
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
        clocks = list(when.CLOCK.finditer(text))
        if not day and not when.DAY.search(text) and not when.REL.search(text) and len(clocks) == 1:
            h, m = map(int, clocks[0].groups())
            if h < 24 and m < 60:
                self.f["clock"] = f"{h:02}:{m:02}"
        return self.preview() if at else self.ask_time()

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
            f"{f['title']}\n{prompt}\nМожно указать другую будущую дату с временем. Часовой пояс · {f['tz']}. Отмена — /cancel."
        )

    def preview(self):
        f = self.f
        tag = secrets.token_hex(6)
        f.update(mode="preview", tag=tag)
        at = when.show(datetime.fromisoformat(f["at"]), f["tz"])
        return msg(
            f"Черновик · {f['title']}\nЖелаемый старт · {when.daystr(f['day'])}\nНапомнить · {at} · {f['tz']}\nПервый шаг · {f['step']}\nИсточник · {f['source']}",
            [
                [("Подтвердить", "d:yes:" + tag)],
                [("Изменить шаг", "d:step:" + tag), ("Изменить время", "d:time:" + tag)],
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
        if act == "step":
            f["mode"] = "edit"
            return msg("Напиши свой первый шаг до пяти минут.")
        if act == "time" or datetime.fromisoformat(f["at"]) <= self.now:
            f["mode"] = "change"
            return self.ask_time()
        if act != "yes":
            return msg(STALE)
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
            if self.f and self.f.get("mode") != "move":
                return msg("Сначала заверши ввод или нажми /cancel.")
            self.f = {"mode": "move", "key": b, "tz": t["zone"]}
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
