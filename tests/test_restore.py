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


def transfer(engine, program, *args):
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


def test_restore_in_separate_cluster(tmp_path):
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
            draft = dialog.handle(owner, f"Напомни завтра в 18:00 {task}", now=START)[0]
            button = draft["rows"][0][0][1]
            dialog.handle(owner, button=button, now=START)
        expected = snapshot(source)
        assert len(expected) == 2 and expected[0][-1] != expected[1][-1]
        assert all(row.state == "waiting" for row in expected)
        archive = tmp_path / "synthetic.dump"
        archive.write_bytes(transfer(source, "pg_dump", "-Fc"))
        transfer(target, "pg_restore", "--single-transaction", "--no-owner", str(archive))
        db.prepare(target, False)
        assert snapshot(target) == expected
        for owner, other in [(301, 302), (302, 301)]:
            cards = Dialog(target).handle(owner, "/tasks", now=START)
            assert len(cards) == 1
            assert expected[owner - 301].title in cards[0]["text"]
            assert expected[other - 301].title not in cards[0]["text"]
        # Never launch a polling process or a delivery loop against a restored snapshot.
        assert snapshot(source) == snapshot(target) == expected
