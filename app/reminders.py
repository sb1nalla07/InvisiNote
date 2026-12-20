import asyncio
import logging
import re
from datetime import UTC, datetime

from app import db
from app.dialog import msg, task_buttons

log = logging.getLogger(__name__)


def reminder_text(title, step):
    # Existing schema 001 stores generated steps as "action · N мин".
    # Legacy manual steps may have no estimate. Don't invent one.
    action = step.strip()
    estimate = ""
    if m := re.search(r"\s*·\s*([1-5])\s*мин\.?$", action, re.IGNORECASE):
        action = action[: m.start()].rstrip()
        n = m[1]
        estimate = " Займёт у вас около " + ("1 минуты" if n == "1" else n + " минут") + "."
    if not action.endswith((".", "!", "?", "…")):
        action += "."
    return f"{title}\nПредлагаю сделать первый шаг: {action}{estimate}"


async def deliver(engine, send, now=None, *, allowed=None):
    t = await asyncio.to_thread(db.claim, engine, now or datetime.now(UTC), allowed)
    if not t:
        return False
    out = msg(
        reminder_text(t["title"], t["step"]),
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
