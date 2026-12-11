"""The connection to Postgres."""

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import config

# The engine holds a pool of open connections to Postgres.
# timeout=3: if Postgres doesn't answer within 3 seconds, give up (we then return 503).
# pool_pre_ping: check a saved connection still works before using it.
engine = create_async_engine(config.DATABASE_URL, connect_args={"timeout": 3}, pool_pre_ping=True)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db():
    """Gives each request its own database session and closes it afterwards.
    Routes ask for it with:  db: AsyncSession = Depends(get_db)"""
    async with SessionLocal() as db:
        yield db
