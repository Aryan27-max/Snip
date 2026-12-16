"""Alembic runs this file to connect to Postgres and apply the migrations."""

import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

import config
from database.models import Base


def run_migrations(connection):
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def main():
    engine = create_async_engine(config.MIGRATIONS_DATABASE_URL)  # the owner: snip_app can't change tables
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


asyncio.run(main())
