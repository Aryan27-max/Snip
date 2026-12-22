"""The outbox: an event is saved in the same transaction as the change it tells about, then sent (Phase 20; FR-MQ6).

Why. "Save the share, commit, then publish link.shared" has a gap: if the API dies (or RabbitMQ is down) right
after the commit, the share exists and nobody ever hears about it. "Publish, then commit" has the opposite gap.
So the request doesn't publish at all. It adds a row to the outbox table INSIDE its own transaction: the share
and its event are committed together, or neither is. A relay in the worker then reads the outbox, publishes each
row to RabbitMQ (with publisher confirms) and marks it sent.

    the request:   BEGIN → change the data → INSERT INTO outbox → COMMIT
    the relay:     every OUTBOX_RELAY_SECONDS: rows not sent yet → publish → published_at = now()

If RabbitMQ is down, rows simply wait and go out when it's back. If the relay dies after publishing but before
marking the row, the row is published again: the same event_id, so every consumer still does its work once
(processed_events). At-least-once sending, exactly-once effect.

Who listens is not the publisher's business (FR-N4): an event goes to snip.events with its type as the routing
key, and any queue bound to that type gets a copy. A new listener needs a queue and a binding, nothing here.

Use it (inside the request's transaction, before its commit):
    await outbox.emit(db, "link.shared", company_id, {"link_id": 12, ...})
    await outbox.emit(db, "trash.erase", company_id, {...}, exchange=rabbit.DELAY, routing_key="trash.erase",
                      delay=timedelta(days=30))
"""

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

import config
from database.db import SessionLocal
from database.models import Outbox, User
from database.tenant import SYSTEM, use_context
from middleware.logs import get_logger
from services.messaging import rabbit
from services.messaging.events import Event, new_event

log = get_logger("services.messaging.outbox")

BATCH = 200  # rows the relay sends per company per run


async def emit(db: AsyncSession | AsyncConnection, type: str, company_id: int, payload: dict, *,
               exchange: str = rabbit.EVENTS, routing_key: str | None = None, delay: timedelta | None = None) -> Event:
    """Adds the event to the outbox, in the caller's transaction (nothing is committed or sent here). Returns it.
    payload must be plain JSON: numbers, strings (dates as ISO strings), lists, dicts."""
    event = new_event(type, company_id, payload)
    # inline(): a plain INSERT that doesn't ask for the new id back (RETURNING would need the right to read the
    # row, and only the relay may read the outbox: row-level security). Whoever makes the change may only add.
    await db.execute(insert(Outbox.__table__).inline().values(
        event_id=event.event_id, company_id=company_id, type=type, payload=event.payload, exchange=exchange,
        routing_key=routing_key or type, delay_ms=int(delay.total_seconds() * 1000) if delay is not None else None,
        created_at=event.occurred_at,
    ))
    return event


async def user_event(db: AsyncSession, type: str, person: User, by: User | None = None, **details) -> Event:
    """An event about a person (user.invited, user.disabled, password.reset_requested ...), done by `by`
    (an admin; None when nobody signed in did it, e.g. Forgot password). Never put a code or a link in details."""
    return await emit(db, type, person.company_id, {
        "actor_id": by.id if by else None, "actor_name": by.full_name if by else None, "target": f"user:{person.id}",
        "user_id": person.id, "user_name": person.full_name, **details,
    })


def as_event(row: Outbox) -> Event:
    """The outbox row as the event it was made from: same event_id, type, company, time and payload."""
    return Event(event_id=row.event_id, type=row.type, company_id=row.company_id,
                 occurred_at=row.created_at, payload=row.payload)


async def relay_once() -> int:
    """Sends what's waiting in the outbox, company by company (row-level security: as "system" inside each).
    Returns how many rows went out. FOR UPDATE SKIP LOCKED: two relays at once never take the same row."""
    sent = 0
    async with SessionLocal() as db:
        await use_context(db, None)
        companies = list(await db.scalars(text("SELECT snip_outbox_companies()")))  # can't return any rows
        await db.commit()
        for company_id in companies:
            await use_context(db, company_id, None, SYSTEM)
            rows = (await db.scalars(
                select(Outbox).where(Outbox.published_at.is_(None)).order_by(Outbox.id).limit(BATCH)
                .with_for_update(skip_locked=True)
            )).all()
            done: list[int] = []
            try:
                for row in rows:
                    delay = timedelta(milliseconds=row.delay_ms) if row.delay_ms is not None else None
                    # A time limit: a RabbitMQ that hangs (say, restarting) must not hold these rows forever. A send
                    # that timed out may still have arrived; it's sent again later, same event_id, done once.
                    await asyncio.wait_for(rabbit.publish(as_event(row), exchange=row.exchange, routing_key=row.routing_key,
                                                          delay=delay), timeout=config.BROKER_TIMEOUT_SECONDS)
                    done.append(row.id)
            finally:  # even if RabbitMQ failed half-way: the rows that did go out are marked, the rest wait
                if done:
                    await db.execute(update(Outbox).where(Outbox.id.in_(done)).values(published_at=func.now()))
                await db.commit()
                sent += len(done)
    if sent:
        log.info("Outbox: sent %d event(s)", sent)
    return sent


async def waiting() -> int:
    """How many events are waiting to be sent, all companies together (for /health)."""
    async with SessionLocal() as db:
        await use_context(db, None)
        total = 0
        for company_id in list(await db.scalars(text("SELECT snip_outbox_companies()"))):
            await use_context(db, company_id, None, SYSTEM)
            total += await db.scalar(select(func.count()).select_from(Outbox).where(Outbox.published_at.is_(None)))
        await db.rollback()
        return total


async def forget_sent(db: AsyncSession, now: datetime | None = None) -> int:
    """Deletes this company's rows sent more than OUTBOX_KEEP_DAYS ago (the clean-up job, one company at a time)."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=config.OUTBOX_KEEP_DAYS)
    return (await db.execute(delete(Outbox).where(Outbox.published_at < cutoff))).rowcount
