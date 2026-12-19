from alembic import context

from app.db import engine_from_env

engine = context.config.attributes.get("engine") or engine_from_env()
with engine.begin() as conn:
    context.configure(connection=conn)
    with context.begin_transaction():
        context.run_migrations()
