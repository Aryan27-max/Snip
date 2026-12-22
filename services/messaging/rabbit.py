"""RabbitMQ: the queues for background work (Module 4; PRD sections 13–14, FR-MQ1, MQ2, MQ7, ID1).

Kafka carries the clicks (services/messaging/kafka.py). RabbitMQ carries everything else that a person shouldn't wait
for: emails, in-app notifications, the audit log, reports and delayed jobs.

THE TOPOLOGY (declared in code at start-up, never by hand: FR-MQ1)

    exchange      kind     what goes there
    snip.events   topic    every business event, routing key = event type ("user.invited", "link.shared" ...)
    snip.delay    direct   messages that must wait (e.g. 30 days) before a worker sees them
    snip.dlx      direct   dead letters: a message that failed for good, routed to <queue>.dlq

    queue           gets                                             retries, then
    email.send      email.send messages only (default exchange)      10 s, 1 min, 10 min  → email.send.dlq
                    (priority 0–10: sign-in codes and resets jump the line, FR-N3)
    notify.inapp    snip.events  #.shared, share.expiring, link.updated, link.deleted, link.spike, user.disabled,
                                 invite.expiring, report.ready, report.failed, system.warning
                                                                     5 s, 30 s, 2 min     → notify.inapp.dlq
    audit.write     snip.events  # (every event)                     5 s, 30 s, 2 min     → audit.write.dlq
    reports.build   snip.events  report.requested (prefetch 1)       30 s, 2 min, 10 min  → reports.build.dlq
    trash.erase     after waiting in trash.erase.wait (snip.delay)   1 min, 10 min, 1 h   → trash.erase.dlq
    later.due       reminders whose wait step ended (snip.delay)     (handled by delayed.py) → later.due.dlq

WAITING (snip.delay; Phase 19, services/messaging/delayed.py). A queue with no consumer and a time-to-live holds a message,
then RabbitMQ "dead-letters" it to the next queue when its time is up. One catch: RabbitMQ only expires the
message at the FRONT of a queue. So a queue must only hold messages that all wait the same time:
    trash.erase.wait       every message waits TRASH_DAYS (30 days)      → trash.erase
    later.wait.1d … .1s    each step waits a fixed 1 d, 1 h, 10 min, 1 min, 10 s or 1 s → later.due
A reminder that must wait 2 days 3 hours hops 1d, 1d, 1h, 1h, 1h; the delayed-jobs worker reads it from
later.due after each step and sends it on to the next one, until it's due.

HOW A RETRY WORKS. Each retry step is a queue with a time-to-live and no consumer, e.g. email.send.retry.10s.
A failed message is copied there (header x-attempt = 1, 2, 3 ...); when its time is up RabbitMQ dead-letters it
back into email.send, and the worker tries again. After the last step it's copied to email.send.dlq with the
reason in the header x-failure-reason (FR-MQ7). The original is acked only AFTER the copy is confirmed, so a
message is never lost in between. Every work queue also has x-dead-letter-exchange = snip.dlx, so a message
RabbitMQ itself rejects ends up in the same .dlq.

WHY email.send ISN'T BOUND TO snip.events (Phase 20). An email that carries a secret (a sign-in code, an invite or
reset link) is queued by the API itself, with the secret encrypted inside the message: a business event like
user.invited goes to every listener, the audit log included, so it must never carry the link. Every other email
depends on the person's choice (in-app and/or email), so the notification worker, which reads that choice, queues
it. Either way it's an email.send message straight to the queue. (Phases 15–19 bound email.send to user.*,
password.* and report.ready as the PRD's table shows; declare_topology() removes those bindings.)

WHY reports.build IS BOUND TO report.requested (Phase 21). The PRD's table sends report jobs to the queue directly.
Here POST /reports saves a report.requested EVENT in the outbox (with the report's row, one transaction), and
reports.build is one of its listeners: the audit log, bound to everything, records who asked for which report,
and nothing else changes. Its retries wait 30 s, 2 min and 10 min (FR-RP4); Phases 15–20 declared 5 s, 30 s and
2 min, so declare_topology() deletes the old reports.build.retry.5s queue (only if it's empty).

Every queue and exchange is durable and every message persistent (FR-MQ2): they survive a broker restart.
Queues use the "classic" type (one local node; priorities need it).
"""

import asyncio
import time
import weakref
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import timedelta

import aio_pika
from aio_pika import DeliveryMode, ExchangeType, Message
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage, AbstractRobustConnection

import config
from middleware.logs import get_logger
from services.messaging.events import BadEvent, Event
from services.messaging.processed_events import Work, handle_once

log = get_logger("rabbit")

EVENTS = "snip.events"
DELAY = "snip.delay"
DEAD_LETTERS = "snip.dlx"
DEFAULT = ""  # RabbitMQ's default exchange: routing key = queue name


def _label(seconds: int) -> str:
    """10 → "10s", 60 → "1m", 3600 → "1h", 86400 → "1d": for retry and wait queue names."""
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


@dataclass(frozen=True)
class WorkQueue:
    """A queue a worker takes jobs from, with its retry steps and its dead-letter queue."""

    name: str
    bindings: tuple[tuple[str, str], ...] = ()  # (exchange, routing key) pairs that feed it
    retry_seconds: tuple[int, ...] = ()  # wait before retry 1, 2, 3 ...; after the last, the .dlq
    max_priority: int | None = None  # 1–255 to let urgent messages jump ahead (0 = lowest)

    @property
    def dlq(self) -> str:
        return f"{self.name}.dlq"

    @property
    def retry_queues(self) -> list[str]:
        return [f"{self.name}.retry.{_label(s)}" for s in self.retry_seconds]


@dataclass(frozen=True)
class WaitQueue:
    """Holds messages published to snip.delay until their wait is over, then hands them to `target`.
    ttl_seconds None: the publisher sets each message's wait (publish(..., delay=timedelta(days=30))).
    ttl_seconds set: every message here waits exactly that long (the reminder steps)."""

    name: str
    target: str  # the work queue that gets them when the wait is over
    routing_keys: tuple[str, ...] = field(default=())
    ttl_seconds: int | None = None


QUEUES = [
    WorkQueue("email.send", retry_seconds=(10, 60, 600), max_priority=10),
    WorkQueue("notify.inapp", tuple((EVENTS, key) for key in (
        "#.shared", "share.expiring", "link.updated", "link.deleted", "link.spike", "user.disabled", "invite.expiring",
        "report.ready", "report.failed", "system.warning")), retry_seconds=(5, 30, 120)),
    WorkQueue("audit.write", ((EVENTS, "#"),), retry_seconds=(5, 30, 120)),
    WorkQueue("reports.build", ((EVENTS, "report.requested"),), retry_seconds=(30, 120, 600)),
    WorkQueue("trash.erase", retry_seconds=(60, 600, 3600)),
    WorkQueue("later.due"),  # no retry queues: services/messaging/delayed.py puts a failed reminder back on a wait step
]
# Bindings an earlier version declared and this one doesn't want: removed on start (a declare only ever adds).
OLD_BINDINGS = [("email.send", EVENTS, "user.*"), ("email.send", EVENTS, "password.*"), ("email.send", EVENTS, "report.ready")]
# Queues an earlier version declared and this one doesn't use: deleted on start, but only while empty (a message in
# one is never thrown away: it's logged, and the queue stays until someone looks).
OLD_QUEUES = ["reports.build.retry.5s"]
LATER_STEPS = (86400, 3600, 600, 60, 10, 1)  # the reminder ladder's waits, longest first (seconds)
WAIT_QUEUES = [
    WaitQueue("trash.erase.wait", target="trash.erase", routing_keys=("trash.erase",)),
    *(WaitQueue(f"later.wait.{_label(s)}", target="later.due", routing_keys=(f"later.{_label(s)}",), ttl_seconds=s)
      for s in LATER_STEPS),
]


# ---------- the connection (one per event loop, like database/redis.py) ----------

_connections: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, AbstractRobustConnection]" = weakref.WeakKeyDictionary()
_publish_channels: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, AbstractChannel]" = weakref.WeakKeyDictionary()


async def connection() -> AbstractRobustConnection:
    """The RabbitMQ connection for the running event loop. "Robust": if the broker restarts, it reconnects
    and re-opens its channels by itself. Raises if the broker can't be reached right now."""
    loop = asyncio.get_running_loop()
    conn = _connections.get(loop)
    if conn is None or conn.is_closed:
        conn = await aio_pika.connect_robust(config.RABBITMQ_URL, timeout=config.BROKER_TIMEOUT_SECONDS,
                                             client_properties={"connection_name": "snip"})
        _connections[loop] = conn
    return conn


async def _publish_channel() -> AbstractChannel:
    """A channel with publisher confirms on: publish() returns only after RabbitMQ has the message safely."""
    loop = asyncio.get_running_loop()
    channel = _publish_channels.get(loop)
    if channel is None or channel.is_closed:
        channel = await (await connection()).channel(publisher_confirms=True)
        _publish_channels[loop] = channel
    return channel


async def rabbit_ok() -> bool:
    """True if RabbitMQ answers now. Never raises."""
    try:
        channel = await asyncio.wait_for(_publish_channel(), timeout=config.BROKER_TIMEOUT_SECONDS)
        return not channel.is_closed
    except Exception:
        return False


async def close_rabbit() -> None:
    """Closes this loop's connection (the API or the worker shutting down)."""
    loop = asyncio.get_running_loop()
    _publish_channels.pop(loop, None)
    conn = _connections.pop(loop, None)
    if conn is not None and not conn.is_closed:
        await conn.close()


# ---------- declaring the topology (FR-MQ1: idempotent, at start-up) ----------


async def declare_queue(channel: AbstractChannel, queue: WorkQueue) -> None:
    """The work queue, its retry queues and its .dlq. Declaring something that already exists with the same
    settings does nothing, so this is safe on every start. (Changing a queue's settings needs the queue
    deleted first: RabbitMQ refuses a declare that differs, and says so.)"""
    dlx = await channel.declare_exchange(DEAD_LETTERS, ExchangeType.DIRECT, durable=True)
    args: dict = {"x-queue-type": "classic", "x-dead-letter-exchange": DEAD_LETTERS, "x-dead-letter-routing-key": queue.dlq}
    if queue.max_priority:
        args["x-max-priority"] = queue.max_priority
    work = await channel.declare_queue(queue.name, durable=True, arguments=args)
    for exchange_name, key in queue.bindings:
        await work.bind(exchange_name, routing_key=key)

    dead = await channel.declare_queue(queue.dlq, durable=True, arguments={"x-queue-type": "classic"})
    await dead.bind(dlx, routing_key=queue.dlq)

    for retry_name, seconds in zip(queue.retry_queues, queue.retry_seconds):
        await channel.declare_queue(retry_name, durable=True, arguments={
            "x-queue-type": "classic",
            "x-message-ttl": seconds * 1000,  # every message here waits this long ...
            "x-dead-letter-exchange": DEFAULT,  # ... then goes back to the work queue
            "x-dead-letter-routing-key": queue.name,
        })


async def declare_topology() -> None:
    """Every exchange, queue and binding Snip uses. Run by the API and the worker when they start."""
    channel = await (await connection()).channel()
    try:
        await channel.declare_exchange(EVENTS, ExchangeType.TOPIC, durable=True)
        await channel.declare_exchange(DELAY, ExchangeType.DIRECT, durable=True)
        await channel.declare_exchange(DEAD_LETTERS, ExchangeType.DIRECT, durable=True)
        for queue in QUEUES:
            await declare_queue(channel, queue)
        for queue_name, exchange_name, key in OLD_BINDINGS:  # removing a binding that isn't there is fine
            await (await channel.get_queue(queue_name, ensure=False)).unbind(exchange_name, routing_key=key)
        for wait in WAIT_QUEUES:
            args = {"x-queue-type": "classic", "x-dead-letter-exchange": DEFAULT, "x-dead-letter-routing-key": wait.target}
            if wait.ttl_seconds:
                args["x-message-ttl"] = wait.ttl_seconds * 1000
            holding = await channel.declare_queue(wait.name, durable=True, arguments=args)
            for key in wait.routing_keys:
                await holding.bind(DELAY, routing_key=key)
    finally:
        await channel.close()
    for name in OLD_QUEUES:
        await _delete_if_empty(name)
    log.info("RabbitMQ topology declared: %d work queues", len(QUEUES))


async def _delete_if_empty(name: str) -> None:
    """Deletes a queue we no longer use. Not there: fine. Not empty: RabbitMQ refuses (and closes the channel,
    so it gets its own); it's logged and kept."""
    channel = await (await connection()).channel()
    try:
        await channel.queue_delete(name, if_empty=True)
    except aio_pika.exceptions.ChannelPreconditionFailed:
        log.warning("Queue %s is no longer used but still holds messages: kept. Look at it in the management UI.", name)
    finally:
        if not channel.is_closed:
            await channel.close()


# ---------- publishing ----------


def _message(event: Event, *, priority: int | None = None, delay: timedelta | None = None, headers: dict | None = None) -> Message:
    return Message(
        event.to_bytes(),
        content_type="application/json",
        delivery_mode=DeliveryMode.PERSISTENT,  # written to disk: survives a broker restart (FR-MQ2)
        message_id=event.event_id,
        type=event.type,
        timestamp=event.occurred_at,
        priority=priority,
        expiration=delay,
        headers=headers or {},
    )


async def publish(event: Event, *, exchange: str = EVENTS, routing_key: str | None = None,
                  priority: int | None = None, delay: timedelta | None = None, headers: dict | None = None) -> None:
    """Sends the event and waits for RabbitMQ to confirm it has it (publisher confirms). Raises if the broker
    is unreachable or refuses it: the caller decides what that means (e.g. keep it in the outbox).

        await publish(new_event("user.invited", company_id, {...}))                     # to whoever listens
        await publish(event, exchange=DEFAULT, routing_key="reports.build")               # straight to a queue
        await publish(event, exchange=DELAY, routing_key="trash.erase", delay=timedelta(days=30))
    """
    channel = await _publish_channel()
    target = channel.default_exchange if exchange == DEFAULT else await channel.get_exchange(exchange, ensure=False)
    await target.publish(_message(event, priority=priority, delay=delay, headers=headers), routing_key=routing_key or event.type)


# ---------- consuming: exactly-once effect, retries, dead letters ----------


class Permanent(Exception):
    """Raise from a consumer's work when trying again can't help (e.g. the mail server said 550 "no such
    mailbox"): the message goes straight to the .dlq, with no retries (PRD FR-EM3)."""


# Told about every failed attempt, after the message is safely in its retry queue or .dlq:
#   on_failure(event, attempt (1, 2, 3 ...), the error, seconds until the next try (None = gave up))
OnFailure = Callable[[Event, int, BaseException, int | None], Awaitable[None]]


def _copy(message: AbstractIncomingMessage, **headers) -> Message:
    """The same message (same body, same event_id), with extra headers. RabbitMQ's own "x-death" history (added
    each time a wait queue hands a message on) is left behind: it isn't ours to send."""
    kept = {k: v for k, v in (message.headers or {}).items() if k != "x-death"}
    return Message(
        message.body, content_type=message.content_type, delivery_mode=DeliveryMode.PERSISTENT,
        message_id=message.message_id, type=message.type, timestamp=message.timestamp, priority=message.priority,
        headers={**kept, **headers},
    )


# ---------- "RabbitMQ seems down": the API stops trying for a while ----------

_down_until = 0.0  # monotonic time; while it's in the future, the API doesn't wait on RabbitMQ


def seems_down() -> bool:
    """True for RABBIT_RETRY_SECONDS after a publish from the API failed: emails then go out directly and delayed
    jobs are left to the clean-up job, without each request waiting for the broker's timeout first."""
    return time.monotonic() < _down_until


def mark_down() -> None:
    global _down_until
    _down_until = time.monotonic() + config.RABBIT_RETRY_SECONDS


def _reason(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


async def handle(channel: AbstractChannel, queue: WorkQueue, consumer: str, work: Work, message: AbstractIncomingMessage,
                 on_failure: OnFailure | None = None) -> str:
    """One delivery, start to end. Returns what happened: "done", "duplicate", "retry" or "dead".

    The message is acked only when its outcome is safe: the work committed, or a copy of it is confirmed
    in a retry queue or the .dlq. If even that copy can't be sent, it's put back (nack + requeue)."""
    event = failure = None
    try:
        event = Event.from_bytes(message.body)
    except BadEvent as exc:  # broken message: retrying can't help
        outcome, target, extra = "dead", queue.dlq, {"x-failure-reason": _reason(exc)}
    else:
        try:
            ran = await handle_once(consumer, event, work)
            await message.ack()
            return "done" if ran else "duplicate"
        except Exception as exc:
            failure = exc
            attempt = int((message.headers or {}).get("x-attempt", 0))
            if attempt < len(queue.retry_queues) and not isinstance(exc, Permanent):
                outcome, target, extra = "retry", queue.retry_queues[attempt], {"x-attempt": attempt + 1, "x-last-error": _reason(exc)}
            else:
                outcome, target, extra = "dead", queue.dlq, {"x-attempt": attempt, "x-failure-reason": _reason(exc)}
            log.warning("%s: event %s failed (attempt %d): %s → %s", consumer, event.event_id, attempt + 1, _reason(exc), target)

    try:
        await channel.default_exchange.publish(_copy(message, **extra), routing_key=target)
    except Exception:
        log.exception("%s: couldn't move a message to %s; putting it back on %s", consumer, target, queue.name)
        await message.nack(requeue=True)
        return "requeued"
    await message.ack()
    if on_failure is not None and event is not None and failure is not None:
        attempt = int((message.headers or {}).get("x-attempt", 0))
        wait = queue.retry_seconds[attempt] if outcome == "retry" else None
        try:
            await on_failure(event, attempt + 1, failure, wait)
        except Exception:  # only bookkeeping: the message itself is already safe
            log.exception("%s: couldn't record the failure of event %s", consumer, event.event_id)
    return outcome


async def consume(queue: WorkQueue, consumer: str, work: Work, stop: asyncio.Event, prefetch: int = 10,
                  on_failure: OnFailure | None = None) -> None:
    """Takes messages from `queue` until `stop` is set; each goes through handle(). `prefetch` is how many
    unacked messages this consumer holds at once. Run several copies safely: the work is done once (FR-ID3)."""
    channel = await (await connection()).channel(publisher_confirms=True)
    await channel.set_qos(prefetch_count=prefetch)
    # declare_queue (passive: it must exist already; it changes nothing), not get_queue(ensure=False): only a
    # declared queue is remembered by the robust channel, which then starts its consumer again after RabbitMQ
    # comes back. With get_queue the worker kept running but stopped consuming (found by the AC24 drill).
    source = await channel.declare_queue(queue.name, passive=True)

    async def on_message(message: AbstractIncomingMessage) -> None:
        await handle(channel, queue, consumer, work, message, on_failure)

    tag = await source.consume(on_message)
    log.info("%s: consuming %s (prefetch %d)", consumer, queue.name, prefetch)
    try:
        await stop.wait()
    finally:
        await source.cancel(tag)
        await channel.close()



# ---------- taking messages back out of a .dlq ----------


async def retry_dead(queue: WorkQueue, event_ids: Iterable[str], limit: int = 10_000) -> set[str]:
    """Moves the dead letters with these event ids from queue.dlq back into the queue, as fresh attempts
    (x-attempt back to 0), with the same body, event_id and priority. Returns the event ids it moved; one
    not found (already retried, or never there) is simply missing from the answer.

    How: read the .dlq message by message without acking. A wanted one is copied to the work queue and, once
    RabbitMQ confirms the copy, acked (removed from the .dlq). The others stay unacked; closing the channel
    puts them back where they were. A message can't be lost: at worst (a crash between copy and ack) it's in
    both places, and processed_events makes sure the work is still done once (FR-EM5)."""
    wanted = set(event_ids)
    moved: set[str] = set()
    if not wanted:
        return moved
    # Its own short connection: a Retry is rare, and closing it is what returns the unwanted messages.
    conn = await aio_pika.connect(config.RABBITMQ_URL, timeout=config.BROKER_TIMEOUT_SECONDS,
                                  client_properties={"connection_name": "snip retry"})
    channel = await conn.channel(publisher_confirms=True)
    try:
        dead = await channel.get_queue(queue.dlq, ensure=False)
        for _ in range(limit):
            message = await dead.get(no_ack=False, fail=False)
            if message is None:  # read them all
                break
            if message.message_id in wanted and message.message_id not in moved:
                headers = {k: v for k, v in (message.headers or {}).items() if k not in ("x-attempt", "x-failure-reason", "x-last-error", "x-death")}
                retries = int(headers.get("x-retried", 0)) + 1
                copy = Message(message.body, content_type=message.content_type, delivery_mode=DeliveryMode.PERSISTENT,
                               message_id=message.message_id, type=message.type, timestamp=message.timestamp,
                               priority=message.priority, headers={**headers, "x-retried": retries})
                await channel.default_exchange.publish(copy, routing_key=queue.name)
                await message.ack()
                moved.add(message.message_id)
                if moved == wanted:
                    break
    finally:
        await conn.close()  # the unacked rest go back into the .dlq
    return moved
