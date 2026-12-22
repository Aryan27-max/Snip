"""The audit log: one row per event, who did what to what and when (Phase 20; PRD "audit_log, append-only", AC19).

The audit worker takes every event from audit.write (bound to snip.events "#": all of them) and adds one row to
audit_log, in the same transaction as processed_events (consumer "audit"), so an event delivered twice is
written once (UNIQUE event_id guards it too). The app's database role may only add and read rows: nothing,
not even the app, can change or delete one (migration 0020). Admins read it on the Audit log page.

    audit_log.event      the event type: link.shared, user.invited, user.disabled ...
    audit_log.actor_id   payload "actor_id": who did it (None: Snip itself, e.g. a reminder)
    audit_log.target     payload "target": what it was done to, e.g. "link:12", "user:7"
    audit_log.details    the rest of the payload: ids, names, what changed. Never a secret: events don't carry
                         codes or links (those travel only inside email.send messages, encrypted)
"""

import asyncio

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import AuditLog
from services.messaging import rabbit
from services.messaging.events import Event

CONSUMER = "audit"  # its name in processed_events
QUEUE = next(q for q in rabbit.QUEUES if q.name == "audit.write")


async def write(db: AsyncSession, event: Event) -> None:
    """The work for one event from audit.write (run once per event: processed_events, consumer "audit")."""
    details = {k: v for k, v in event.payload.items() if k not in ("actor_id", "target")}
    await db.execute(insert(AuditLog).values(
        company_id=event.company_id, event_id=event.event_id, event=event.type, actor_id=event.payload.get("actor_id"),
        target=(event.payload.get("target") or None), at=event.occurred_at, details=details,
    ).on_conflict_do_nothing(constraint="audit_log_once_per_event"))


async def consume(stop: asyncio.Event) -> None:
    """The worker's audit consumer, until `stop` is set. A failure retries at +5 s, +30 s, +2 min."""
    await rabbit.consume(QUEUE, CONSUMER, write, stop)
