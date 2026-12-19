import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import postgresql_binaries

from tools import demo
from tools.isolated import isolated


def test_cyrillic_profile(tmp_path, monkeypatch):
    profile = tmp_path / "Пользователь"
    source = profile / "Программы" / "postgresql"
    shutil.copytree(postgresql_binaries.bin().parent, source)
    monkeypatch.setattr(postgresql_binaries, "bin", lambda: source / "bin")
    monkeypatch.setattr(tempfile, "tempdir", str(profile))
    real_run = subprocess.run
    commands = []

    def spy(command, **kwargs):
        name = Path(command[0]).stem
        if name in ("initdb", "pg_ctl"):
            commands.append(name)
            assert all(part.isascii() for part in command)
            assert str(kwargs["cwd"]).isascii()
            for var in ("TMP", "TEMP", "TMPDIR"):
                assert Path(kwargs["env"][var]) == kwargs["cwd"]
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    with isolated() as engine, engine.connect() as conn:
        assert conn.exec_driver_sql("SHOW server_encoding").scalar() == "UTF8"
        assert conn.exec_driver_sql("SELECT 'Подарок'").scalar() == "Подарок"
    assert commands == ["initdb", "pg_ctl", "pg_ctl"]
    assert (source / "bin").is_dir()


def test_browser_is_optional(monkeypatch, capsys):
    opened = []

    def unavailable(url):
        opened.append(url)
        raise OSError("no default browser")

    monkeypatch.setattr(demo.webbrowser, "open", unavailable)
    monkeypatch.setattr(sys, "argv", ["tools.demo"])
    demo.announce_ready("Running")
    assert not opened
    monkeypatch.setattr(sys, "argv", ["tools.demo", "--open"])
    demo.announce_ready("Running")
    assert opened == ["http://127.0.0.1:8765/"]
    assert opened[0] in capsys.readouterr().out
