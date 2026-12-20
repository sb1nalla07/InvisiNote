"""Private, serialized conversation. The sender ID is supplied by the adapter."""

import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from app import db, deadlines, when
from app.ai import INVALID, UNCLEAR, Gateway, obvious_noise

STALE = "Кнопка устарела или задача недоступна. Открой /tasks."
WELCOME = (
    "Привет! Это InvisiNote — бот для мягкого старта задач.\n\n"
    "Напиши или скажи задачу и её дедлайн. Я напомню, когда пора начать, и предложу сделать первый шаг."
)
ASK = "Задачу принял. Когда ты хочешь, чтобы я напомнил тебе?"
LATER = "Когда тебе напомнить в следующий раз?"
EDIT = "Напиши или скажи новое название задачи или дедлайн"
UPDATED = "Хорошо, информацию о задаче обновил"
DONE = "Поздравляю! Надеюсь, мой микро-шаг тебе помог. Жду следующих задач."
DELETED = "Задача удалена."
REFUSE = {
    "нет",
    "не надо",
    "не нужно",
    "не хочу",
    "нет спасибо",
    "нет, спасибо",
    "оставь",
    "оставь как есть",
    "отмена",
    "не меняй",
    "всё хорошо",
    "ок",
    "окей",
    "спасибо",
}
LIST = [("Изменить", "edit"), ("Удалить", "delete")]
ACTIONS = [("Сделал", "done"), ("Позже", "later"), ("Разбей ещё", "split"), ("Удалить", "delete")]


def msg(text, rows=None):
    return {"text": text, "rows": rows or []}


def buttons(t, items):
    opts = [(label, f"u:{key}:{t['id'].hex}:{t['version']}") for label, key in items]
    return [opts[i : i + 2] for i in range(0, len(opts), 2)]


def card(t):
    loc = t["due"].astimezone(ZoneInfo(t["zone"]))
    stamp = loc.strftime("%H:%M:%S %d.%m.%Y" if loc.second else "%H:%M %d.%m.%Y")
    state = {
        "waiting": f"Напоминание в {stamp} ({t['zone']}).",
        "sent": f"Напоминание отправлено {stamp} ({t['zone']}).",
        "sending": "Напоминание отправляется.",
        "unknown": "Доставка напоминания не подтверждена.",
        "off": "Напоминание отключено.",
    }[t["state"]]
    return msg(f"{t['title'].rstrip('.')}.\n\n{state}", buttons(t, LIST))


def describe(step, split=False):
    action = step.strip()
    duration = ""
    if m := re.search(r"\s*·\s*([1-5])\s*мин\.?$", action, re.IGNORECASE):
        action = action[: m.start()].rstrip()
        n = m[1]
        duration = (
            (" Займёт около " if split else " Это займёт у тебя около ")
            + ("1 минуты" if n == "1" else n + " минут")
            + "."
        )
    if not action.endswith((".", "?", "!", "…")):
        action += "."
    if action[:1].isupper() and action[1:2].islower():
        action = action[:1].lower() + action[1:]
    return action + duration


def recorded(due, now, automatic=False):
    text = f"Хорошо, записал. Напомню через {deadlines.interval(due - now)}."
    if automatic:
        text += " Хочешь, я поставлю другое время напоминания?"
    return msg(text)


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
            r = Turn(
                c, user, (now or datetime.now(UTC)).replace(microsecond=0), self.api, self.clock_url
            )
            if device_data is not None:
                result = r.sync(device_data)
            else:
                # The local demo already runs in the device browser.
                if browser_zone and (local := when.device_zone(browser_zone)):
                    r.tz = local
                result = r.handle(text.strip(), button, audio)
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
        self.clock_url = clock_url

        # Ignore pre-UX3 draft and edit state, never auto-save it after upgrade.
        if self.f.get("ux") != 3 or self.f.get("until", "") < self.now.isoformat():
            self.f = {}

    def wait(self, mode, **fields):
        self.f = {
            "ux": 3,
            "mode": mode,
            "until": (self.now + timedelta(hours=24)).isoformat(),
            **fields,
        }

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
        old, self.f = self.f, {}
        if "pending" in old:
            created = datetime.fromisoformat(old["received"])
            req = deadlines.parse(old["pending"], created, tz)
            req.title = old["title"]
            answer = self.create(req, old["plan"])
        else:
            answer = msg(f"Время устройства · {tz}")
        if old.get("sync_tag"):
            answer["remove_keyboard"] = True
        return answer

    def handle(self, text, b, audio):
        if b:
            return self.action(b)
        if audio is not None:
            if not self.api.key:
                return msg("Сейчас голос недоступен. Напиши дело текстом.")
            text = self.api.hear(self.u, *audio).strip()
            if text.startswith("/"):
                return msg(INVALID)
        if not text or "\x00" in text:
            return msg(INVALID)
        if len(text) > 300:
            return msg("Напиши задачу текстом до 300 символов.")
        cmd = text.split()[0].lower().split("@")[0]
        if cmd in ("/start", "/cancel", "/tasks"):
            remove = bool(self.f.get("sync_tag"))
            if cmd == "/tasks":
                tasks = db.query(
                    self.c,
                    """SELECT t.*,a.state,a.due FROM tasks t JOIN alarms a ON t.id=a.task
                  WHERE t.owner=:u AND NOT t.done ORDER BY a.due,t.created""",
                    u=self.u,
                )
                return [card(t) for t in tasks] or msg("Активных задач пока нет.")
            self.f = {}
            answer = msg(
                WELCOME if cmd == "/start" else "Ввод отменён. Сохранённые задачи без изменений."
            )
            if remove:
                answer["remove_keyboard"] = True
            return answer
        if cmd.startswith("/"):
            return msg("Не знаю такой команды." if re.fullmatch(r"/[a-z]\w*", cmd) else INVALID)
        low = text.casefold().strip(" .!?")
        mode = self.f.get("mode")
        if low == "сверить время":
            self.wait("zone")
            return self.time_request()
        if mode == "zone":
            if tz := when.zone(text):
                return self.set_zone(tz)
            return self.time_request()
        if not self.tz and not self.clock_url and (tz := when.zone(text)):
            return self.set_zone(tz)
        if mode and (
            low in REFUSE or re.fullmatch(r"нет[, ]+(?:всё|все) (?:нормально|хорошо|ок)", low)
        ):
            self.f = {}
            return msg(
                "Хорошо, оставляю как есть."
                if mode != "missing"
                else "Хорошо, напоминание не ставлю."
            )
        if mode in ("offer", "later") and low in ("да", "давай", "хочу", "да, давай"):
            return msg(LATER)
        if mode == "edit":
            return self.edit(text)
        req = deadlines.parse(text, self.now, self.tz or "UTC")
        if mode in ("offer", "later") and (
            (not req.title and (req.hard or req.soft or req.error))
            or re.match(r"^(?:напомни )?за (?:\d+|\w+) (?:дн|ден|час|минут)", low)
        ):
            return self.override(text)
        if not req.title:
            if req.error:
                return msg(req.error)
            if mode == "missing":
                if not req.error and not (req.hard or req.soft):
                    return msg(INVALID)
                req.title = self.f["title"]
                if self.f.get("hard_due") and not req.hard:
                    req.hard = datetime.fromisoformat(self.f["hard_due"])
                    if req.soft and req.soft >= req.hard:
                        return msg(deadlines.CONFLICT)
            elif not any(c.isalpha() for c in text):
                return msg(INVALID)
            else:
                return msg(UNCLEAR)
        return self.accept(req, text)

    def accept(self, req, text):
        if obvious_noise(req.title):
            return msg(INVALID)
        needs_zone = not self.tz
        timed = bool(req.hard or req.soft or req.error)
        plan, label = self.api.plan(self.u, req.title, classify=not timed)
        if plan is None:
            return msg(label)
        if not timed:
            self.wait("missing", title=req.title)
            return msg(ASK)
        if needs_zone:
            self.wait(
                "zone", pending=text, received=self.now.isoformat(), title=req.title, plan=plan
            )
            return self.time_request()
        return self.create(req, plan)

    def create(self, req, plan):
        if req.error or not (req.hard or req.soft) or (req.soft or req.hard) <= self.now:
            self.wait(
                "missing",
                title=req.title,
                hard_due=req.hard.isoformat() if req.hard and req.hard > self.now else None,
            )
            return msg(req.error or deadlines.PAST)
        auto = req.soft is None
        try:
            due = req.soft or deadlines.automatic(self.now, req.hard, plan["lead_minutes"], self.tz)
        except ValueError:
            self.wait("missing", title=req.title)
            return msg(deadlines.PAST)
        t = db.save(
            self.c,
            self.u,
            dict(
                plan,
                id=uuid4().hex,
                title=req.title,
                tz=self.tz,
                at=due,
                hard_due=req.hard,
                automatic=auto,
                day=due.astimezone(ZoneInfo(self.tz)).date(),
            ),
        )
        self.f = {}
        if auto:
            self.follow("offer", t)
        return recorded(due, self.now, auto)

    def follow(self, mode, t):
        self.wait(mode, tid=t["id"].hex, v=t["version"])

    def current(self):
        t = db.load_task(self.c, self.u, self.f["tid"])
        if not t or t["version"] != self.f["v"] or t["state"] == "sending":
            self.f = {}
            return None
        return t

    def override(self, text):
        t = self.current()
        if not t:
            return msg(STALE)
        req = deadlines.parse(text, self.now, t["zone"], known_hard=t["hard_due"])
        due = req.soft or req.hard
        if req.error or not due or req.title or (req.soft and req.hard):
            return msg(req.error or deadlines.BAD_TIME)
        if t["hard_due"] and due >= t["hard_due"]:
            return msg(deadlines.CONFLICT)
        db.revise(self.c, t, due=due, automatic=False)
        self.f = {}
        return recorded(due, self.now)

    def edit(self, text):
        t = self.current()
        if not t:
            return msg(STALE)
        req = deadlines.parse(
            text, self.now, t["zone"], default_hard=bool(t["hard_due"]), known_hard=t["hard_due"]
        )
        if req.error:
            return msg(req.error)
        if not req.title and not (req.hard or req.soft):
            return msg(INVALID)
        changes = {}
        if req.title and req.title != t["title"]:
            plan, label = self.api.plan(self.u, req.title)
            if plan is None:
                return msg(label)
            changes.update(plan, title=req.title)
        hard = req.hard or t["hard_due"]
        due = req.soft
        if req.hard:
            changes["hard_due"] = hard
            # A user-set alarm is independent of the submission date.
            if (
                not due
                and t["state"] == "waiting"
                and not t["automatic"]
                and self.now < t["due"] < hard
            ):
                due = t["due"]
        if due:
            if hard and due >= hard:
                return msg(deadlines.CONFLICT)
            changes["automatic"] = False
        elif req.hard or (changes and t["automatic"] and t["state"] == "waiting"):
            try:
                due = deadlines.automatic(
                    self.now, hard, changes.get("lead_minutes", t["lead_minutes"]), t["zone"]
                )
            except ValueError:
                return msg(deadlines.PAST)
            changes["automatic"] = True
        db.revise(self.c, t, due=due, **changes)
        self.f = {}
        return msg(UPDATED)

    def action(self, b):
        match = re.fullmatch(r"u:(done|later|split|delete|edit):([0-9a-f]{32}):([0-9]{1,9})", b)
        if not match:
            return msg(STALE)
        act, tid, v = match.groups()
        t = db.load_task(self.c, self.u, tid)
        if not t or t["version"] != int(v) or t["state"] == "sending":
            return msg(STALE)
        if act == "edit":
            self.follow("edit", t)
            return msg(EDIT)
        if act == "delete":
            db.query(self.c, "DELETE FROM tasks WHERE id=:tid AND owner=:u", tid=tid, u=self.u)
            if self.f.get("tid") == tid:
                self.f = {}
            return msg(DELETED)
        if t["state"] not in ("sent", "unknown"):
            return msg(STALE)
        if act == "done":
            db.revise(self.c, t, done=True)
            if self.f.get("tid") == tid:
                self.f = {}
            return msg(DONE)
        if act == "later":
            try:
                due = deadlines.postpone(self.now, t["hard_due"], t["later_minutes"])
            except ValueError:
                return msg("Срок сдачи уже наступил. Измени его в /tasks.")
            t = db.revise(self.c, t, due=due, automatic=False)
            self.follow("later", t)
            return msg(LATER)
        plan, label = self.api.plan(self.u, t["title"], previous=t["step"])
        if plan is None:
            return msg(label)
        t = db.revise(self.c, t, **plan)
        return msg(
            "Хорошо, тогда давай поступим по-другому. Предлагаю " + describe(t["step"], True),
            buttons(t, ACTIONS),
        )
