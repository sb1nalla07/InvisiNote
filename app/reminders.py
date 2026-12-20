import asyncio
import logging
from datetime import UTC, datetime

from app import db
from app.dialog import msg, task_buttons

log = logging.getLogger(__name__)


async def deliver(engine, send, now=None, *, allowed=None):
    t = await asyncio.to_thread(db.claim, engine, now or datetime.now(UTC), allowed)
    if not t:
        return False
    out = msg(
        f"{t['title']}\nЕсли удобно, можно сделать первый шаг.\n{t['step']}",
        task_buttons({**t, "state": "sent"}),
    )
    state = "sent"
    try:
        await send(t["owner"], out)
    except Exception:  # noqa: BLE001 - cross-service boundary, never log secrets or resend
        state = "unknown"
        log.warning("Delivery not confirmed")
    await asyncio.to_thread(db.finish, engine, t["id"], state)
    return True


async def run(engine, send, *, allowed=None):
    while True:
        try:
            if await deliver(engine, send, allowed=allowed):
                continue
        except Exception:  # noqa: BLE001 - cross-service boundary, never log secrets or resend
            log.error("Reminder service unavailable")
        await asyncio.sleep(1)
