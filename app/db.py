import os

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
    if upgrade:
        migrate(engine)
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
        if not current or current != head:
            raise SystemExit(
                "Схема PostgreSQL не готова. Проверь выбранную базу. "
                "Для новой базы InvisiNote задай RUN_MIGRATIONS=1."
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


def confirm(c, owner, f):
    # Draft UUID becomes the permanent idempotency key.
    args = {
        "owner": owner,
        "tid": f["id"],
        "title": f["title"],
        "step": f["step"],
        "source": f["source"],
        "day": f["day"],
        "tz": f["tz"],
        "at": f["at"],
    }
    row = query(
        c,
        """INSERT INTO tasks(id,owner,title,step,source,wanted,zone)
 VALUES(:tid,:owner,:title,:step,:source,:day,:tz)
 ON CONFLICT(id) DO NOTHING RETURNING id""",
        **args,
    ).first()
    if row:
        query(c, "INSERT INTO alarms(task,due,state) VALUES (:tid,:at,'waiting')", **args)
    return load_task(c, owner, f["id"])


def claim(engine, now, allowed=None):
    with engine.begin() as c:
        task = query(
            c,
            """SELECT t.*,a.due FROM alarms a JOIN tasks t ON t.id=a.task
   WHERE a.state='waiting' AND NOT t.done AND a.due<=:now
   AND (:everyone OR t.owner = ANY(CAST(:owners AS bigint[])))
   ORDER BY a.due LIMIT 1 FOR UPDATE OF t,a SKIP LOCKED""",
            now=now,
            everyone=not allowed,
            owners=list(allowed or ()),
        ).first()
        if task:
            query(c, "UPDATE alarms SET state='sending' WHERE task=:tid", tid=task["id"])
        return task


def finish(engine, tid, state):
    with engine.begin() as c:
        query(c, "UPDATE alarms SET state=:s WHERE task=:tid AND state='sending'", tid=tid, s=state)


def recover(engine):
    # Only at startup of the single sender. An interrupted call may have reached Telegram.
    with engine.begin() as c:
        query(c, "UPDATE alarms SET state='unknown' WHERE state='sending'")
