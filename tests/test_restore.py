"""Rehearse a logical backup offline with two disposable PostgreSQL servers."""

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import postgresql_binaries

from app import db
from app.dialog import Dialog
from tools.isolated import cluster

START = datetime(2026, 12, 20, 12, tzinfo=UTC)


def transfer(engine, program, *args, data=None):
    url = engine.url
    assert url.host == "127.0.0.1" and url.username == "localtest"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env["PGPASSWORD"] = url.password
    exe = Path(postgresql_binaries.bin()) / (program + (".exe" if os.name == "nt" else ""))
    return subprocess.run(
        [
            str(exe),
            "-h",
            url.host,
            "-p",
            str(url.port),
            "-U",
            url.username,
            "-d",
            url.database,
            "-w",
            *args,
        ],
        env=env,
        input=data,
        check=True,
        stdout=subprocess.PIPE,
        timeout=45,
    ).stdout


def snapshot(engine):
    with engine.connect() as c:
        return c.exec_driver_sql(
            """SELECT t.id, t.owner, t.title, t.zone, t.step, a.state, a.due
               FROM tasks t JOIN alarms a ON a.task=t.id ORDER BY t.owner"""
        ).all()


def test_restore_in_separate_cluster():
    with cluster() as (source, _), cluster() as (target, _):
        assert source.url.port != target.url.port
        db.prepare(source, True)
        dialog = Dialog(source)
        for owner, zone, task in [
            (301, "Москва", "купить подарок"),
            (302, "Амстердам", "собрать портфолио"),
        ]:
            dialog.handle(owner, "/start test", now=START)
            dialog.handle(owner, zone, now=START)
            result = dialog.handle(owner, f"Напомни завтра в 18:00 {task}", now=START)[0]
            assert not result["rows"] and "записал" in result["text"]
        expected = snapshot(source)
        assert len(expected) == 2 and expected[0][-1] != expected[1][-1]
        assert all(row.state == "waiting" for row in expected)
        archive = transfer(source, "pg_dump", "-Fc")
        transfer(target, "pg_restore", "--single-transaction", "--no-owner", data=archive)
        db.prepare(target, False)
        assert snapshot(target) == expected
        for owner, other in [(301, 302), (302, 301)]:
            cards = Dialog(target).handle(owner, "/tasks", now=START)
            assert len(cards) == 1
            assert expected[owner - 301].title in cards[0]["text"]
            assert expected[other - 301].title not in cards[0]["text"]
        # Never launch a polling process or a delivery loop against a restored snapshot.
        assert snapshot(source) == snapshot(target) == expected


def test_upgrade_with_existing_reminders():
    from alembic import command
    from alembic.config import Config

    with cluster() as (engine, _):
        cfg = Config("alembic.ini")
        cfg.attributes["engine"] = engine
        command.upgrade(cfg, "001")
        with engine.begin() as c:
            c.exec_driver_sql("""
                INSERT INTO chats(owner,zone,flow)
                VALUES (1,'UTC','{"mode":"draft","title":"Старая задача"}'), (2,'UTC','{}');
                INSERT INTO tasks(id, owner, title,step,source,wanted,zone)
                SELECT gen_random_uuid(), owner,'Задача','Открыть файл · 1 мин','шаблон',
                  '2026-12-21','UTC' FROM chats;
                INSERT INTO alarms(task,due,state)
                SELECT id, '2026-12-21T11:00:00Z', CASE owner WHEN 1 THEN 'waiting' ELSE 'sent' END
                FROM tasks
            """)
        before = snapshot(engine)
        db.prepare(engine, True)
        db.prepare(engine, False)
        assert len(before) == 2 and snapshot(engine) == before
        with engine.connect() as c:
            assert not c.exec_driver_sql("SELECT count(hard_due) FROM tasks").scalar()
        assert len(Dialog(engine).handle(1, "/tasks", now=START)) == 1
        Dialog(engine).handle(1, "через минуту", now=START)
        assert snapshot(engine) == before
