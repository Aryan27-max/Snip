"""Do a message's work exactly once, even when the message arrives more than once (PRD FR-ID1, FR-ID3).

The pattern every consumer uses:

    BEGIN
    INSERT INTO processed_events (consumer, event_id) ... ON CONFLICT DO NOTHING
    nothing inserted  → a duplicate: ROLLBACK and report "already done" (the caller still acks the message)
    a row inserted    → do the work in the same transaction, COMMIT, then the caller acks

If the work fails, the whole transaction rolls back, the row with it, so a retry can do the work again.
If the process dies after COMMIT but before the ack, the broker sends the message again; this time the
INSERT finds the row and the work is skipped. Several copies of a consumer can run at once: the primary
key lets only one of them insert the row, and the other waits, then sees the conflict (FR-ID3).

Use it:
    async def send_welcome(db, event): ...           # the work: any database changes go through db
    did_it = await handle_once("email", event, send_welcome)
"""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import SessionLocal
from database.models import ProcessedEvent
from database.tenant import SYSTEM, use_context
from services.messaging.events import Event

Work = Callable[[AsyncSession, Event], Awaitable[None]]


async def first_time(db: AsyncSession, consumer: str, event_id: str) -> bool:
    """Marks the event as done by this consumer, inside the caller's transaction. True the first time;
    False if it was already done (the row exists, or another copy of the consumer just inserted it)."""
    added = await db.execute(
        insert(ProcessedEvent).values(consumer=consumer, event_id=event_id)
        .on_conflict_do_nothing(index_elements=["consumer", "event_id"])
        .returning(ProcessedEvent.event_id)
    )
    return added.first() is not None


async def handle_once(consumer: str, event: Event, work: Work) -> bool:
    """Runs work(db, event) unless this consumer already did this event. True if the work ran now, False if
    it was a duplicate. The worker acts as "system" inside the event's company (row-level security).
    An exception from work rolls everything back and is raised again, so the caller can retry."""
    async with SessionLocal() as db:
        await use_context(db, event.company_id, None, SYSTEM)
        try:
            if not await first_time(db, consumer, event.event_id):
                await db.rollback()
                return False
            await work(db, event)
            await db.commit()
            return True
        except BaseException:
            await db.rollback()
            raise


async def forget_old(db: AsyncSession, now: datetime | None = None) -> int:
    """Deletes this company's rows older than PROCESSED_EVENTS_DAYS (the clean-up job, one company at a time)."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=config.PROCESSED_EVENTS_DAYS)
    return (await db.execute(delete(ProcessedEvent).where(ProcessedEvent.processed_at < cutoff))).rowcount
