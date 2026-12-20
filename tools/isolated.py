"""Throwaway PostgreSQL for local demo/tests. Ignore all configured connection URLs."""

import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import postgresql_binaries

from app.db import make_engine, migrate


def _short_path(path):
    """Use an existing Windows 8.3 alias when available."""
    if os.name != "nt" or str(path).isascii():
        return path
    import ctypes
    from ctypes import wintypes

    short = ctypes.WinDLL("kernel32").GetShortPathNameW
    short.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    short.restype = wintypes.DWORD
    buf = ctypes.create_unicode_buffer(32768)
    size = short(str(path), buf, len(buf))
    return Path(buf.value) if 0 < size < len(buf) else path


def _workspace():
    # 8.3 aliases may be disabled. Only create a new private, random directory.
    temp = Path(tempfile.gettempdir())
    cwd = Path.cwd()
    fallback = [Path(cwd.anchor), Path(temp.anchor)] if os.name == "nt" else [Path("/tmp")]
    # Prefer native ASCII paths to Windows 8.3 aliases under non-ASCII profiles.
    # An unprivileged initdb cannot always traverse private pytest ancestors.
    for parent in dict.fromkeys((temp, cwd, _short_path(temp), _short_path(cwd), *fallback)):
        if not str(parent).isascii():
            continue
        try:
            return tempfile.TemporaryDirectory(prefix="inote-", dir=parent)
        except OSError:
            continue
    raise RuntimeError(
        "PostgreSQL needs a writable ASCII path. Set TEMP and TMP to a writable "
        "folder such as C:\\InvisiNoteTemp, then restart start.cmd."
    )


def _allow_windows_owner(root):
    """Allow initdb to use our scratch directory after it drops admin groups."""
    system = Path(os.environ["SystemRoot"]) / "System32"
    identity = subprocess.check_output(
        [str(system / "whoami.exe"), "/user", "/fo", "csv", "/nh"], timeout=10
    )
    sid = re.search(rb'"(S-1-\d+(?:-\d+)+)"\s*$', identity)
    if not sid:
        raise RuntimeError("Could not identify Windows user for temporary PostgreSQL")
    # Explicit, inheritable access for this user only. Never change the parent
    # TEMP directory or grant access to all local accounts.
    subprocess.run(
        [str(system / "icacls.exe"), str(root), "/grant:r", f"*{sid[1].decode('ascii')}:(OI)(CI)F"],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=10,
    )


@contextmanager
def cluster():
    base = Path(postgresql_binaries.bin()).absolute()
    with _workspace() as work:
        root = Path(work)
        if os.name == "nt":
            _allow_windows_owner(root)
        # initdb also uses the installation's share/ and lib/ paths during bootstrap.
        # An ASCII data directory alone does not protect a Cyrillic Windows profile.
        if not str(base).isascii():
            shutil.copytree(base.parent, root / "pgsql", symlinks=os.name != "nt")
            base = root / "pgsql" / "bin"
        env = dict(os.environ, TEMP=work, TMP=work, TMPDIR=work, LC_ALL="C", LANG="C", LANGUAGE="C")
        pwd = secrets.token_hex(18)
        password = root / "pw"
        password.write_text(pwd + "\n", encoding="ascii")
        data = root / "db"
        # Hand initdb an existing empty directory. It can initialise it in
        # place without walking up and trying to recreate protected parents.
        data.mkdir()

        def run(name, *args):
            exe = base / (name + (".exe" if os.name == "nt" else ""))
            subprocess.run(
                [str(exe), "-D", str(data), *args],
                check=True,
                cwd=root,
                env=env,
                stdout=subprocess.DEVNULL,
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

                def restart():
                    engine.dispose()
                    run("pg_ctl", "-m", "fast", "-w", "stop")
                    run("pg_ctl", "-l", str(root / "log"), "-w", "start")

                yield engine, restart
            finally:
                engine.dispose()
        finally:
            run("pg_ctl", "-m", "fast", "-w", "stop")


@contextmanager
def isolated():
    with cluster() as (engine, _):
        migrate(engine)
        yield engine
