import asyncio
import logging
from datetime import UTC, datetime

from app import db
from app.dialog import ACTIONS, buttons, describe, msg

log = logging.getLogger(__name__)


def reminder_text(title, step):
    return (
        f"Привет! Напоминаю про твою задачу - {title.rstrip('.')}.\n\n"
        f"Давай сделаем первый шаг - {describe(step)} Удачи!"
    )


async def deliver(engine, send, now=None, *, allowed=None):
    t = await asyncio.to_thread(db.claim, engine, now or datetime.now(UTC), allowed)
    if not t:
        return False
    out = msg(
        reminder_text(t["title"], t["step"]),
        buttons(t, ACTIONS),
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
