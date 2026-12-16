"""The connection to Postgres."""

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import config
from middleware.logs import get_logger

log = get_logger("database")

# The engine holds a pool of open connections to Postgres: DB_POOL_SIZE (20, the PRD's number) and no extra,
# so under load the 21st request waits for a free connection (the load test watches for that).
# timeout=3: if Postgres doesn't answer within 3 seconds, give up (we then return 503).
# pool_pre_ping: check a saved connection still works before using it.
engine = create_async_engine(
    config.DATABASE_URL, connect_args={"timeout": 3}, pool_pre_ping=True, pool_size=config.DB_POOL_SIZE, max_overflow=0
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db():
    """Gives each request its own database session and closes it afterwards.
    Routes ask for it with:  db: AsyncSession = Depends(get_db)

    If the route fails, anything it didn't commit is rolled back, so a half-finished
    change (a user saved but the email never sent) can't be saved by accident."""
    async with SessionLocal() as db:
        try:
            yield db
        except Exception:
            try:
                await db.rollback()
            except Exception:  # the connection may already be broken
                log.warning("Rollback failed after an error", exc_info=True)
            raise  # the route's error still decides the answer
