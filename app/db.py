import os

from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import create_engine, text


def make_engine(url):
    url = url.replace("postgres://", "postgresql://", 1).replace(
        "postgresql://", "postgresql+psycopg://", 1
    )
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("Нужна PostgreSQL")
    return create_engine(
        url,
        pool_size=4,
        max_overflow=3,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 6},
    )


def engine_from_env():
    load_dotenv()
    url = os.getenv("DATABASE_URL")
    if not url:
        raise SystemExit("Задай DATABASE_URL в .env или переменных окружения")
    return make_engine(url)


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


def claim(engine, now):
    with engine.begin() as c:
        task = query(
            c,
            """SELECT t.*,a.due FROM alarms a JOIN tasks t ON t.id=a.task
   WHERE a.state='waiting' AND NOT t.done AND a.due<=:now
   ORDER BY a.due LIMIT 1 FOR UPDATE OF t,a SKIP LOCKED""",
            now=now,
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
