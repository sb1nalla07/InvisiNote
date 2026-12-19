"""Read-only, offline scan of tracked Git trees. Prints paths, never secret values."""

import re
import subprocess
from pathlib import Path

PATTERNS = [
    rb"gsk_[a-zA-Z0-9_-]{20,}",
    rb"\b\d{7,13}:[\w-]{30,}",
    rb"(?i)postgres(?:ql)?(?:\+psycopg)?://[^\s:/]+:[^\s@{}]+@",
    rb"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----",
    rb"(?m)^(?:GROQ_API_KEY|BOT_TOKEN|DATABASE_URL)[ \t]*=[ \t]*[^\s#]",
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
    page = Path("tools/demo.html").read_bytes()
    safe = not any(k in page for k in (b"GROQ_API_KEY", b"BOT_TOKEN", b"DATABASE_URL"))
    print(
        f"commits={len(revisions)} blobs={len(seen)} .env_ignored={ignored} hits={len(hits)} html_no_credentials={safe}"
    )
    for name in sorted(hits):
        print(name.decode(errors="replace"))
    if hits or not ignored or not safe:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
