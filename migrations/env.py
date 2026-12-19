"""Alembic environment. Reads DATABASE_URL; never prints it.

Online:   python -m alembic -c migrations/alembic.ini upgrade head
Offline:  python -m alembic -c migrations/alembic.ini upgrade head --sql
"""

import asyncio
import os

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.engine import Connection

from core.db import SCHEMA, make_engine, metadata

OFFLINE_URL = "postgresql+psycopg://offline/offline"


def _configure(**kwargs) -> None:
    context.configure(
        target_metadata=metadata,
        version_table_schema=SCHEMA,
        include_schemas=True,
        **kwargs,
    )


def run_offline() -> None:
    _configure(url=os.environ.get("DATABASE_URL") or OFFLINE_URL, literal_binds=True)
    with context.begin_transaction():
        context.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        context.run_migrations()


def _run(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        context.run_migrations()


async def run_online() -> None:
    engine = make_engine()
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


load_dotenv(".env")
if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
