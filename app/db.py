import os
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, text


def make_engine(url):
    if isinstance(url, str):
        if url.startswith(("postgres://", "postgresql://")):
            url = "postgresql+psycopg://" + url.split("://", 1)[1]
        if not url.startswith("postgresql+psycopg://"):
            raise ValueError("Нужна PostgreSQL")
    elif not isinstance(url, URL) or url.drivername != "postgresql+psycopg":
        raise ValueError("Нужна PostgreSQL")
    return create_engine(
        url,
        pool_size=4,
        max_overflow=3,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 6},
    )


def settings(env):
    url = env.get("DATABASE_URL", "").strip()
    host = env.get("DB_HOST", "").strip()
    if url and host:
        raise SystemExit("Оставь только один вариант подключения — DATABASE_URL или DB_HOST.")
    if url:
        return url
    if not host or not env.get("DB_PASSWORD"):
        raise SystemExit("Задай DB_HOST и DB_PASSWORD либо DATABASE_URL.")
    if any(ch in host for ch in "/:@, ") or any(ch.isspace() for ch in host):
        raise SystemExit("Укажи в DB_HOST только имя хоста без протокола и порта.")
    try:
        port = int(env.get("DB_PORT") or "5432")
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SystemExit("Проверь DB_PORT. Стандартный порт PostgreSQL — 5432.") from None
    return URL.create(
        "postgresql+psycopg",
        username=env.get("DB_USER") or "invisibot",
        password=env["DB_PASSWORD"],
        host=host,
        port=port,
        database=env.get("DB_NAME") or "invisinote",
    )


def engine_from_env():
    load_dotenv()
    return make_engine(settings(os.environ))


def prepare(engine, upgrade):
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    if head == "001":
        raise SystemExit("Для UX-3 загрузи файл 002.py в migrations/versions и пересобери проект.")
    if upgrade:
        migrate(engine)
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
        if not current or current != head:
            raise SystemExit(
                "Схема PostgreSQL не готова. Проверь выбранную базу. "
                "После проверки резервной копии задай RUN_MIGRATIONS=1 для обновления."
            )
    print(f"PostgreSQL подключена. Схема {head} готова.", flush=True)


def migrate(engine):
    config = Config("alembic.ini")
    config.attributes["engine"] = engine
    command.upgrade(config, "head")


def query(c, sql, **args):
    return c.execute(text(sql), args).mappings()


def load_task(c, owner, tid):
    return query(
        c,
        """SELECT t.*, a.due,a.state FROM tasks t JOIN alarms a ON t.id=a.task
 WHERE t.id=:tid AND t.owner=:owner AND NOT t.done FOR UPDATE OF t,a""",
        owner=owner,
        tid=tid,
    ).first()


def save(c, owner, f):
    args = {"owner": owner, **f}
    row = query(
        c,
        """INSERT INTO tasks
    (id,owner,title,step,source,wanted,zone,hard_due,lead_minutes,later_minutes,automatic)
    VALUES(:id,:owner,:title,:step,:source,:day,:tz,:hard_due,:lead_minutes,:later_minutes,:automatic)
    ON CONFLICT(id) DO NOTHING RETURNING id""",
        **args,
    ).first()
    if row:
        query(c, "INSERT INTO alarms(task,due,state) VALUES (:id,:at,'waiting')", **args)
    return load_task(c, owner, f["id"])


def revise(c, t, *, due=None, **changes):
    """Call only with a locked, version-checked row. Omitted due preserves sent/off state."""
    values = {**t, **changes}
    if due:
        values["wanted"] = due.astimezone(ZoneInfo(t["zone"])).date()
        query(c, "UPDATE alarms SET due=:due,state='waiting' WHERE task=:id", due=due, id=t["id"])
    query(
        c,
        """UPDATE tasks SET title=:title,step=:step,source=:source,wanted=:wanted,
        hard_due=:hard_due,lead_minutes=:lead_minutes,later_minutes=:later_minutes,
        automatic=:automatic,version=version+1,done=:done
        WHERE id=:id AND owner=:owner AND version=:version""",
        **values,
    )
    return load_task(c, t["owner"], t["id"])


def claim(engine, now, allowed=None):
    with engine.begin() as c:
        # A late restart must not send a prompt after the submission deadline.
        query(
            c,
            """UPDATE alarms a SET state='off' FROM tasks t
                    WHERE a.task=t.id AND a.state='waiting' AND a.due<=:now
                    AND t.hard_due<=:now""",
            now=now,
        )
        task = query(
            c,
            """SELECT t.*,a.due FROM alarms a JOIN tasks t ON t.id=a.task
   WHERE a.state='waiting' AND NOT t.done AND a.due<=:now AND (t.hard_due IS NULL OR t.hard_due>:now)
   AND (:everyone OR t.owner = ANY(CAST(:owners AS bigint[])))
   ORDER BY a.due LIMIT 1 FOR UPDATE OF t,a SKIP LOCKED""",
            now=now,
            everyone=not allowed,
            owners=list(allowed or ()),
        ).first()
        if task:
            query(c, "UPDATE alarms SET state='sending' WHERE task=:tid", tid=task["id"])
            version = query(
                c,
                "UPDATE tasks SET version=version+1 WHERE id=:tid RETURNING version",
                tid=task["id"],
            ).one()["version"]
            return {**task, "version": version}
        return None


def finish(engine, tid, state):
    with engine.begin() as c:
        query(c, "UPDATE alarms SET state=:s WHERE task=:tid AND state='sending'", tid=tid, s=state)


def recover(engine):
    # Only at startup of the single sender. An interrupted call may have reached Telegram.
    with engine.begin() as c:
        query(c, "UPDATE alarms SET state='unknown' WHERE state='sending'")
