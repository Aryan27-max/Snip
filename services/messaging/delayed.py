"""Delayed jobs: work that must happen later, done by RabbitMQ messages that wait (Phase 19; PRD FR-DJ1–DJ3, AC22).

No cron job looks for things to do. Each job is a message sent at the moment something happens; RabbitMQ holds
it until its time, then hands it to the worker.

    job              sent when                          reaches the worker                then
    trash.erase      a link goes to Trash               TRASH_DAYS (30) later             erases the link (FR-DJ1)
    share.expiring   a link is shared until a date      SHARE_REMINDER_HOURS (24) before  published to snip.events (FR-DJ2)
                                                        the share ends
    invite.expiring  an invite is sent or resent        INVITE_REMINDER_HOURS (6) before  published to snip.events (FR-DJ3)
                                                        the invite ends

share.expiring and invite.expiring land in notify.inapp; Phase 20's notifications turn them into in-app notices
(the Viewer and the sharer; the Admin). A share still stops working on its end date with no job at all: the read
rule compares the date with now() (FR-S3).

NOTHING IS CANCELLED. A message can't cheaply be taken back out of RabbitMQ. So each one carries what was true
when it was sent (the link's deleted_at; the share's id and end date; the invite's id and end date), and when it
arrives the worker checks that this is still true. Restored, shared again with a new date, resent, revoked,
accepted: the old message finds things changed and does nothing. The new state sent its own message.

HOW THEY WAIT (services/messaging/rabbit.py, snip.delay):
    trash.erase  → trash.erase.wait, every message waiting the same 30 days → trash.erase → erase() below
    reminders    → a ladder of queues that each wait a fixed time (1 d, 1 h, 10 min, 1 min, 10 s, 1 s) → later.due.
                   The worker reads later.due: not due yet → onto the longest step that doesn't overshoot; due → check
                   it's still wanted, publish it. (One queue can't hold different waits: RabbitMQ only expires the
                   message at its front, so a 30-day reminder would hold up a 1-day one behind it.)

SENDING GOES THROUGH THE OUTBOX (Phase 20, services/messaging/outbox.py). The request saves the job in the outbox table in
its own transaction (the link goes to Trash and its erase message are committed together), and the worker's relay
sends it to RabbitMQ. A job is never lost, and RabbitMQ being down never slows or breaks the request. The clean-up
job's Trash safety net (TRASH_BACKSTOP_HOURS after the 30 days, services/cleanup.py) should now never be needed.
"""

import asyncio
from datetime import datetime, timedelta, timezone

from aio_pika.abc import AbstractChannel, AbstractIncomingMessage
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import SessionLocal
from database.models import Link, LinkShare, MagicLink
from database.tenant import SYSTEM, use_context
from middleware.logs import get_logger
from services.messaging import outbox, rabbit
from services.messaging.events import BadEvent, Event
from services.links.redirects import forget

log = get_logger("services.messaging.delayed")

TRASH_QUEUE = next(q for q in rabbit.QUEUES if q.name == "trash.erase")
LATER_QUEUE = next(q for q in rabbit.QUEUES if q.name == "later.due")
ERASE_CONSUMER = "trash.erase"  # its name in processed_events
RETRY_STEP = 60  # a reminder whose check failed (say Postgres is down) goes round the 1-minute step ...
MAX_TRIES = 10  # ... at most this many times, then to later.due.dlq
EARLY_SLACK = timedelta(minutes=1)  # an erase message never acts more than this before its time


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)


# ---------- sending (the API, inside the request's transaction) ----------


def step_for(seconds_left: float) -> int:
    """The ladder step to wait on next: the longest one that doesn't go past the due time (1 s for the last bit).
    2 days 3 hours left → 86400 (1 d); 50 min → 600 (10 min); 0.4 s → 1."""
    for step in rabbit.LATER_STEPS:
        if seconds_left >= step:
            return step
    return rabbit.LATER_STEPS[-1]


def step_key(seconds_left: float) -> str:
    """snip.delay's routing key for that step, e.g. "later.1d"."""
    return f"later.{rabbit._label(step_for(seconds_left))}"


async def erase_later(db: AsyncSession, link: Link) -> Event:
    """FR-DJ1: call when a link moves to Trash, before the commit. Once sent, the message waits
    TRASH_ERASE_SECONDS (30 days) in trash.erase.wait."""
    payload = {"link_id": link.id, "code": link.code, "deleted_at": link.deleted_at.isoformat()}
    return await outbox.emit(db, "trash.erase", link.company_id, payload, exchange=rabbit.DELAY,
                             routing_key="trash.erase", delay=timedelta(seconds=config.TRASH_ERASE_SECONDS))


async def remind_at(db: AsyncSession, type: str, company_id: int, payload: dict, due: datetime) -> Event | None:
    """A reminder that comes back at `due`, saved in the caller's transaction. A time already past: none (None)."""
    left = (due - _now()).total_seconds()
    if left <= 0:
        return None
    return await outbox.emit(db, type, company_id, {**payload, "due_at": due.isoformat()},
                             exchange=rabbit.DELAY, routing_key=step_key(left))


async def remind_share_ending(db: AsyncSession, company_id: int, share_id: int, link_id: int, viewer_id: int,
                              shared_by: int | None, ends_at: datetime, *, link_label: str, viewer_name: str) -> Event | None:
    """FR-DJ2: share.expiring SHARE_REMINDER_HOURS before the end. A share that ends sooner than that gets none.
    The names are for the notice's wording (services/notify/notifications.py)."""
    payload = {"share_id": share_id, "link_id": link_id, "viewer_id": viewer_id, "shared_by": shared_by,
               "expires_at": ends_at.isoformat(), "target": f"share:{share_id}", "label": link_label,
               "viewer_name": viewer_name}
    return await remind_at(db, "share.expiring", company_id, payload, ends_at - timedelta(hours=config.SHARE_REMINDER_HOURS))


async def remind_invite_ending(db: AsyncSession, invite: MagicLink, company_id: int, user_name: str) -> Event | None:
    """FR-DJ3: invite.expiring INVITE_REMINDER_HOURS before the invite link stops working, for the Admin."""
    payload = {"invite_id": invite.id, "user_id": invite.user_id, "sent_by": invite.sent_by,
               "expires_at": invite.expires_at.isoformat(), "target": f"user:{invite.user_id}", "user_name": user_name}
    return await remind_at(db, "invite.expiring", company_id, payload,
                           invite.expires_at - timedelta(hours=config.INVITE_REMINDER_HOURS))


# ---------- trash.erase (the worker) ----------


async def erase(db: AsyncSession, event: Event) -> None:
    """The work for one trash.erase message (run once per event: processed_events). Erases the link only if it is
    still in Trash since the very moment this message was sent for. Its clicks, history and shares go with it."""
    payload = event.payload
    deleted_at = _time(payload["deleted_at"])
    if _now() < deleted_at + timedelta(seconds=config.TRASH_ERASE_SECONDS) - EARLY_SLACK:
        log.warning("trash.erase for link %s arrived early (event %s): not erased", payload["link_id"], event.event_id)
        return
    gone = delete(Link).where(Link.id == payload["link_id"], Link.deleted_at == deleted_at).returning(Link.code)
    codes = list((await db.execute(gone)).scalars())
    if not codes:
        log.info("Link %s not erased: restored, trashed again since, or already erased", payload["link_id"])
        return
    await db.commit()  # with the processed_events row: erased and marked done together
    await forget(*codes)  # the redirect answers 404 from now on, not 410
    log.info("Erased link %s (%s) after its time in Trash", payload["link_id"], codes[0])


async def consume_erase(stop: asyncio.Event) -> None:
    """The worker's trash.erase consumer, until `stop` is set. A failure retries at +1 min, +10 min, +1 h."""
    await rabbit.consume(TRASH_QUEUE, ERASE_CONSUMER, erase, stop)


# ---------- reminders (the worker) ----------


async def _share_still_ending(db: AsyncSession, payload: dict) -> bool:
    share = await db.scalar(select(LinkShare).where(LinkShare.id == payload["share_id"]))
    if share is None or share.expires_at != _time(payload["expires_at"]) or share.expires_at <= _now():
        return False  # removed, or shared again with another end date (that one has its own reminder)
    link = await db.scalar(select(Link).where(Link.id == share.link_id))
    return link is not None and link.deleted_at is None  # a link in Trash can't be opened anyway


async def _invite_still_open(db: AsyncSession, payload: dict) -> bool:
    invite = await db.scalar(select(MagicLink).where(MagicLink.id == payload["invite_id"], MagicLink.purpose == "invite"))
    return (invite is not None and invite.used_at is None and invite.revoked_at is None
            and invite.expires_at == _time(payload["expires_at"]) and invite.expires_at > _now())


CHECKS = {"share.expiring": _share_still_ending, "invite.expiring": _invite_still_open}


async def still_wanted(event: Event) -> bool:
    """Is this reminder still true now? Run inside the event's company, as "system" (row-level security)."""
    check = CHECKS.get(event.type)
    if check is None:
        raise rabbit.Permanent(f"no delayed job called {event.type!r}")
    async with SessionLocal() as db:
        await use_context(db, event.company_id, None, SYSTEM)
        return await check(db, event.payload)


async def _move(channel: AbstractChannel, message: AbstractIncomingMessage, exchange: str, routing_key: str,
                outcome: str, **headers) -> str:
    """Copies the message on (same body and event_id), then acks the original: never lost in between."""
    try:
        target = channel.default_exchange if exchange == rabbit.DEFAULT else await channel.get_exchange(exchange, ensure=False)
        await target.publish(rabbit._copy(message, **headers), routing_key=routing_key)
    except Exception:
        log.exception("Couldn't move a reminder to %s; putting it back on %s", routing_key, LATER_QUEUE.name)
        await message.nack(requeue=True)
        return "requeued"
    await message.ack()
    return outcome


async def step(channel: AbstractChannel, message: AbstractIncomingMessage) -> str:
    """One message from later.due. Returns "waiting" (onto the next step), "sent" (published to snip.events),
    "dropped" (no longer true), "retry" (the check failed; back in a minute) or "dead" (later.due.dlq)."""
    try:
        event = Event.from_bytes(message.body)
        due = _time(event.payload["due_at"])
    except (BadEvent, KeyError, TypeError, ValueError) as exc:
        return await _move(channel, message, rabbit.DEFAULT, LATER_QUEUE.dlq, "dead", **{"x-failure-reason": rabbit._reason(exc)})

    left = (due - _now()).total_seconds()
    if left > 0:
        return await _move(channel, message, rabbit.DELAY, step_key(left), "waiting")

    try:
        if not await still_wanted(event):
            await message.ack()
            log.info("%s (event %s) no longer needed: nothing sent", event.type, event.event_id)
            return "dropped"
        await rabbit.publish(event)  # to snip.events; the same event_id every time, so listeners act on it once
    except Exception as exc:
        tries = int((message.headers or {}).get("x-attempt", 0)) + 1
        if isinstance(exc, rabbit.Permanent) or tries >= MAX_TRIES:
            log.warning("%s (event %s) failed for good: %s", event.type, event.event_id, rabbit._reason(exc))
            return await _move(channel, message, rabbit.DEFAULT, LATER_QUEUE.dlq, "dead",
                               **{"x-attempt": tries, "x-failure-reason": rabbit._reason(exc)})
        log.warning("%s (event %s) failed (try %d): %s; again in %d s", event.type, event.event_id, tries,
                    rabbit._reason(exc), RETRY_STEP)
        return await _move(channel, message, rabbit.DELAY, step_key(RETRY_STEP), "retry",
                           **{"x-attempt": tries, "x-last-error": rabbit._reason(exc)})
    await message.ack()
    log.info("Sent %s (event %s), due %s", event.type, event.event_id, due.isoformat(timespec="seconds"))
    return "sent"


async def consume_later(stop: asyncio.Event, prefetch: int = 20) -> None:
    """The worker's later.due consumer, until `stop` is set."""
    channel = await (await rabbit.connection()).channel(publisher_confirms=True)
    await channel.set_qos(prefetch_count=prefetch)
    source = await channel.get_queue(LATER_QUEUE.name, ensure=False)

    async def on_message(message: AbstractIncomingMessage) -> None:
        await step(channel, message)

    tag = await source.consume(on_message)
    log.info("delayed jobs: consuming %s", LATER_QUEUE.name)
    try:
        await stop.wait()
    finally:
        await source.cancel(tag)
        await channel.close()
