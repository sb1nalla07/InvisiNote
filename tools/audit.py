"""Read-only, offline scan of tracked Git trees. Prints paths, never secret values."""

import re
import subprocess
from pathlib import Path

CLIENT_KEYS = (b"GROQ_API_KEY", b"BOT_TOKEN", b"DATABASE_URL", b"DB_PASSWORD")
PATTERNS = [
    rb"\b(?:gh[pousr]_|github_pat_)[a-zA-Z0-9_]{26,}",
    rb"gsk_[a-zA-Z0-9_-]{20,}",
    rb"\b\d{7,13}:[\w-]{30,}",
    rb"(?i)postgres(?:ql)?(?:\+psycopg)?://[^\s:/]+:[^\s@{}]+@",
    rb"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----",
    rb"(?m)^(?:GROQ_API_KEY|BOT_TOKEN|DATABASE_URL|DB_PASSWORD|GH_TOKEN|GITHUB_TOKEN)[ \t]*=[ \t]*[^\s#]",
]


def git(*args):
    return subprocess.check_output(["git", *args])


def main():
    seen = set()
    hits = set()
    revisions = git("rev-list", "--all").splitlines()
    if not revisions:
        raise SystemExit("Пустая история")
    for rev in revisions:
        for row in git("ls-tree", "-r", "-z", rev.decode()).split(b"\0"):
            if not row:
                continue
            info, name = row.split(b"\t", 1)
            oid = info.split()[-1]
            if name.split(b"/")[-1] == b".env":
                hits.add(name)
            if oid in seen:
                continue
            seen.add(oid)
            data = git("cat-file", "blob", oid.decode())
            if any(re.search(pat, data) for pat in PATTERNS):
                hits.add(name)
    ignored = (
        subprocess.run(["git", "check-ignore", "-q", "--no-index", ".env"], check=False).returncode
        == 0
    )
    clients = [
        Path("tools/demo.html"),
        Path("app/clock.html"),
        *Path("landing").glob("*.html"),
        *Path("landing").glob("*.js"),
    ]
    safe = all(not any(k in page.read_bytes() for k in CLIENT_KEYS) for page in clients)
    print(
        f"commits={len(revisions)} blobs={len(seen)} .env_ignored={ignored} hits={len(hits)} html_no_credentials={safe}"
    )
    for name in sorted(hits):
        print(name.decode(errors="replace"))
    if hits or not ignored or not safe:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
