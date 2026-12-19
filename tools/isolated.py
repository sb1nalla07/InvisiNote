"""Throwaway PostgreSQL for local demo/tests. Ignore all configured connection URLs."""

import os
import secrets
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path

from app.db import make_engine, migrate


@contextmanager
def isolated():
    base = Path(find_spec("pgserver").origin).parent / "pginstall" / "bin"
    with tempfile.TemporaryDirectory(prefix="inote-") as work:
        root = Path(work)
        pwd = secrets.token_hex(18)
        password = root / "pw"
        password.write_text(pwd + "\n", encoding="ascii")
        data = root / "db"

        def run(name, *args):
            exe = base / (name + (".exe" if os.name == "nt" else ""))
            subprocess.run(
                [str(exe), "-D", str(data), *args], check=True, stdout=subprocess.DEVNULL
            )

        run(
            "initdb",
            "-U",
            "localtest",
            "--auth=scram-sha-256",
            "--pwfile=" + str(password),
            "--no-locale",
            "-E",
            "UTF8",
        )
        password.unlink()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (data / "postgresql.conf").open("a") as out:
            out.write(
                f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n"
            )
        run("pg_ctl", "-l", str(root / "log"), "-w", "start")
        try:
            engine = make_engine(f"postgresql://localtest:{pwd}@127.0.0.1:{port}/postgres")
            try:
                migrate(engine)
                yield engine
            finally:
                engine.dispose()
        finally:
            run("pg_ctl", "-m", "fast", "-w", "stop")
