"""One Telegram poller for each persistent InvisiNote database."""

import asyncio
from contextlib import asynccontextmanager

from sqlalchemy.exc import SQLAlchemyError

from app import db


@asynccontextmanager
async def production(engine, upgrade, attempts=21):
    # Detach the physical session so a locked connection never goes back to the pool.
    with engine.connect() as session:
        session.execution_options(isolation_level="AUTOCOMMIT")
        session.detach()
        for attempt in range(attempts):
            if session.exec_driver_sql("SELECT pg_try_advisory_lock(7394101701)").scalar_one():
                break
            if attempt + 1 == attempts:
                raise SystemExit("В этой базе уже работает InvisiNote. Оставь одну реплику.")
            if not attempt:
                print("Жду завершения предыдущего процесса InvisiNote.", flush=True)
            await asyncio.sleep(1)
        db.prepare(engine, upgrade)
        yield session


async def watch(session):
    # Stop this poller if a DB restart or a broken connection releases its lock.
    while True:
        await asyncio.sleep(10)
        try:
            await asyncio.to_thread(session.exec_driver_sql, "SELECT 1")
        except SQLAlchemyError:
            raise RuntimeError("Потеряно соединение с PostgreSQL. Нужен перезапуск.") from None
