from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.db import claim, confirm, query, recover


def test_conflict(db):
    now = datetime.now(UTC)
    f = {
        "id": uuid4().hex,
        "title": "подарок",
        "step": "Идеи",
        "source": "test",
        "day": now.date(),
        "tz": "UTC",
        "at": now,
    }
    with db.begin() as c:
        query(c, "INSERT INTO chats(owner) VALUES (10)")

    def add(_):
        with db.begin() as c:
            return confirm(c, 10, f)["id"]

    with ThreadPoolExecutor(2) as pool:
        assert len(set(pool.map(add, range(2)))) == 1
    assert claim(db, now - timedelta(seconds=1)) is None
    with ThreadPoolExecutor(2) as pool:
        assert sum(bool(t) for t in pool.map(lambda _: claim(db, now), range(2))) == 1
    recover(db)
    assert claim(db, now) is None
    with db.begin() as c:
        assert query(c, "select state from alarms").one()["state"] == "unknown"
