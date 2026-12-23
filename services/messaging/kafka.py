"""Kafka: the click stream (Module 4, our choice instead of the PRD's RabbitMQ clicks.write queue).

Why Kafka for clicks: they're many small events a second, Kafka keeps them in order per link (the key), and
it keeps them for days after they're read, so the click writer can be replayed from any point (AC16).

    topic     partitions   key         kept      read by
    clicks    3            link id     7 days    the click writer (worker), in batches of 200

Topics are created here in code at start-up (auto-creation is switched off on the local broker, so a typo in
a topic name fails loudly instead of quietly making a new topic). Names get KAFKA_TOPIC_PREFIX in front: the
test run uses its own topics.

The producer (one per event loop, like database/redis.py) is what the redirect sends clicks with
(services/links/clicks.py). acks="all" plus idempotence: Kafka confirms only once the click is written, and a resend
after a network hiccup can't store it twice. The click writer's consumer group is click_writer_group().
"""

import asyncio
import time
import weakref
from dataclasses import dataclass

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import (InvalidProducerEpoch, KafkaTimeoutError, OutOfOrderSequenceNumber, ProducerFenced,
                             UnknownProducerId)

import config
from middleware.logs import get_logger

log = get_logger("kafka")

SEVEN_DAYS_MS = 7 * 24 * 3600 * 1000


@dataclass(frozen=True)
class Topic:
    name: str  # without the prefix
    partitions: int
    retention_ms: int

    @property
    def full_name(self) -> str:
        return f"{config.KAFKA_TOPIC_PREFIX}{self.name}"


CLICKS = Topic("clicks", partitions=3, retention_ms=SEVEN_DAYS_MS)
TOPICS = [CLICKS]


def click_writer_group() -> str:
    """The click writer's consumer group: every worker joins it, and Kafka gives each one some partitions,
    so each click is read by one worker. Kafka remembers how far the group got (its committed offsets)."""
    return f"{config.KAFKA_TOPIC_PREFIX}click-writer"


def _admin() -> AIOKafkaAdminClient:
    return AIOKafkaAdminClient(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS, client_id="snip-admin",
                               request_timeout_ms=int(config.BROKER_TIMEOUT_SECONDS * 1000))


async def declare_topics() -> list[str]:
    """Creates any topic in TOPICS that doesn't exist yet; returns the names it created. Safe on every start.
    One local broker, so each partition has one copy (replication factor 1)."""
    admin = _admin()
    await asyncio.wait_for(admin.start(), timeout=config.BROKER_TIMEOUT_SECONDS)
    try:
        existing = set(await admin.list_topics())
        missing = [t for t in TOPICS if t.full_name not in existing]
        if missing:
            await admin.create_topics([
                NewTopic(t.full_name, num_partitions=t.partitions, replication_factor=1,
                         topic_configs={"retention.ms": str(t.retention_ms)})
                for t in missing
            ])
            log.info("Kafka topics created: %s", ", ".join(t.full_name for t in missing))
        return [t.full_name for t in missing]
    finally:
        await admin.close()


async def kafka_ok() -> bool:
    """True if the Kafka broker answers now. Never raises."""
    admin = _admin()
    try:
        await asyncio.wait_for(admin.start(), timeout=config.BROKER_TIMEOUT_SECONDS)
        await asyncio.wait_for(admin.list_topics(), timeout=config.BROKER_TIMEOUT_SECONDS)
        return True
    except Exception:
        return False
    finally:
        try:
            await admin.close()
        except Exception:
            pass


# ---------- the producer (one per event loop) ----------


@dataclass
class _ProducerState:
    producer: AIOKafkaProducer | None = None
    down_until: float = 0.0  # Kafka is marked down: redirects skip it until this time ("is Kafka down?" below)
    start_after: float = 0.0  # a start failed: no new start before this time
    starting: bool = False  # a start is under way: other callers get None meanwhile, never a second producer
    slow_in_a_row: int = 0  # sends not confirmed in time since the last one that was (see send_was_slow)


_producers: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _ProducerState]" = weakref.WeakKeyDictionary()
_stopping: set[asyncio.Task] = set()  # old producers being stopped in the background (held so they finish)

# Errors after which a producer can never send again. The idempotent producer numbers its batches, and Kafka
# refuses a batch whose number isn't the next one it expects. aiokafka 0.15 also numbers a batch it gives up on
# before sending (the topic had no leader for longer than request_timeout_ms, as while the broker restarts), so
# after a restart Kafka refuses every later batch with OutOfOrderSequenceNumber, and aiokafka never starts the
# numbering again. Only a new producer (a new producer id, numbered from 0) can send. Found by the Module 4
# Kafka drill (AC24): one API process lost every click after Kafka came back.
BROKEN = (OutOfOrderSequenceNumber, InvalidProducerEpoch, ProducerFenced, UnknownProducerId)
# A send that wasn't confirmed in time: our own limit (KAFKA_SEND_TIMEOUT_MS) or aiokafka's. Kafka may be fine.
SLOW = (TimeoutError, KafkaTimeoutError)


async def producer() -> AIOKafkaProducer | None:
    """The started producer for this event loop, or None if Kafka can't be reached right now.

    The first call connects (at most BROKER_TIMEOUT_SECONDS; the API does it at start-up, so visitors don't).
    If that fails, calls in the next KAFKA_RETRY_SECONDS return None at once instead of trying again: a broker
    that's down must not slow every redirect down."""
    loop = asyncio.get_running_loop()
    state = _producers.setdefault(loop, _ProducerState())
    if state.producer is not None:
        return state.producer
    if state.starting or time.monotonic() < state.start_after:
        return None  # being started (the caller buffers its click instead of waiting), or failed a moment ago
    state.starting = True
    try:
        candidate = AIOKafkaProducer(
            bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS, client_id="snip-api",
            acks="all",  # confirmed only once written (on one broker: to its log)
            enable_idempotence=True,  # a retried send can't be stored twice
            linger_ms=2,  # wait up to 2 ms to send clicks together: fewer, bigger requests under load
            request_timeout_ms=int(config.BROKER_TIMEOUT_SECONDS * 1000),
        )
        try:
            await asyncio.wait_for(candidate.start(), timeout=config.BROKER_TIMEOUT_SECONDS)
        except Exception as exc:
            # Kafka is marked down too, so redirects skip it and the buffer's resend makes the next try, not a visitor.
            state.start_after = state.down_until = time.monotonic() + config.KAFKA_RETRY_SECONDS
            log.warning("Kafka producer couldn't start (%s); trying again in %ss", type(exc).__name__, config.KAFKA_RETRY_SECONDS)
            try:
                await candidate.stop()
            except Exception:
                pass
            return None
        state.producer = candidate
        return candidate
    finally:
        state.starting = False


def replace_producer() -> None:
    """Drops this loop's producer after a BROKEN error (see BROKEN), so the next producer() call starts a new one.
    The old one is stopped in the background, never inside a visitor's request. No click is lost: each click it
    still held was put in the buffer by its redirect, and one that arrives twice is saved once (its event_id)."""
    state = _producers.get(asyncio.get_running_loop())
    if state is None or state.producer is None:
        return
    old, state.producer = state.producer, None
    log.warning("Kafka refused this producer's numbering (after a broker restart); starting a new producer")
    task = asyncio.get_running_loop().create_task(_stop_quietly(old))
    _stopping.add(task)
    task.add_done_callback(_stopping.discard)


async def _stop_quietly(old: AIOKafkaProducer) -> None:
    try:
        await asyncio.wait_for(old.stop(), timeout=config.BROKER_TIMEOUT_SECONDS)
    except Exception:
        pass  # it was broken anyway; what it still held is in the buffer


# ---------- is Kafka down? (what the redirect asks before sending a click) ----------
#
#   a send gets through          Kafka is up: the mark is lifted, the count of slow sends starts again
#   a send fails with an error   Kafka said no: marked down at once
#   a send is slow (SLOW)        counted; marked down only after KAFKA_SLOW_SENDS_IN_A_ROW in a row
#
# While it's marked down, redirects skip Kafka (their clicks go to the buffer) and only the buffer's resend tries
# it (services/links/clicks.py, flush_buffer). A failed resend keeps the mark; the first one that gets through
# lifts it. So redirects never wait on a Kafka that's still down (Module 4 lab, finding 5: when the resend lifted
# the mark before trying, redirect p95 went from 11 ms to 202 ms during an outage).


def mark_down() -> None:
    """Skip Kafka for KAFKA_RETRY_SECONDS (the producer keeps reconnecting by itself)."""
    _producers.setdefault(asyncio.get_running_loop(), _ProducerState()).down_until = time.monotonic() + config.KAFKA_RETRY_SECONDS


def is_marked_down() -> bool:
    state = _producers.get(asyncio.get_running_loop())
    return state is not None and time.monotonic() < state.down_until


def send_worked() -> None:
    """A click got through: Kafka is up."""
    state = _producers.get(asyncio.get_running_loop())
    if state is not None:
        state.down_until = 0.0
        state.slow_in_a_row = 0


def send_was_slow() -> None:
    """A click wasn't confirmed in time. Under heavy load that happens to a click now and then while Kafka is
    fine, so Kafka counts as down only after KAFKA_SLOW_SENDS_IN_A_ROW slow sends with none getting through in
    between. (It used to be one: under the lab's full load one slow confirmation sent every click of the next
    second to the buffer, at 1,600 clicks a second per process: Module 4 lab, finding 4.)"""
    state = _producers.setdefault(asyncio.get_running_loop(), _ProducerState())
    state.slow_in_a_row += 1
    if state.slow_in_a_row >= config.KAFKA_SLOW_SENDS_IN_A_ROW:
        mark_down()


async def close_kafka() -> None:
    """Stops this loop's producer, sending anything it still holds (the API or a test shutting down)."""
    state = _producers.pop(asyncio.get_running_loop(), None)
    if state is not None and state.producer is not None:
        try:
            await asyncio.wait_for(state.producer.stop(), timeout=config.BROKER_TIMEOUT_SECONDS)
        except Exception:
            log.warning("Kafka producer didn't stop cleanly", exc_info=True)


# ---------- how far behind a consumer group is ----------


async def progress(group: str, topic: str) -> dict | None:
    """How far `group` has got through `topic` (Phase 22, the System health page), or None if Kafka can't be asked:
        end        messages ever written to the topic (the sum of every partition's end offset)
        done       how far the group has committed: for the clicks, saved in Postgres
        behind     messages written but not committed yet: for the clicks, "published but not saved"
        consumers  members of the group now (worker processes reading the topic)
    Two readings a few seconds apart give "in" and "saved" per second. A group that never committed counts from
    the start of the topic (older messages were already deleted by the topic's retention)."""
    admin = _admin()
    consumer = AIOKafkaConsumer(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS, enable_auto_commit=False,
                                request_timeout_ms=int(config.BROKER_TIMEOUT_SECONDS * 1000))  # no group: only reads offsets
    try:
        await asyncio.wait_for(admin.start(), timeout=config.BROKER_TIMEOUT_SECONDS)
        await asyncio.wait_for(consumer.start(), timeout=config.BROKER_TIMEOUT_SECONDS)
        [described] = await admin.describe_topics([topic])
        partitions = [TopicPartition(topic, p["partition"]) for p in described["partitions"]]
        [groups] = await admin.describe_consumer_groups([group])
        # One (error_code, group_id, state, protocol_type, protocol, members) per group asked about.
        consumers = sum(len(g[5]) for g in groups.groups if g[1] == group)
        if not partitions:
            return {"end": 0, "done": 0, "behind": 0, "consumers": consumers}
        committed = await admin.list_consumer_group_offsets(group, partitions=partitions)  # {tp: OffsetAndMetadata}
        ends = await consumer.end_offsets(partitions)
        starts = await consumer.beginning_offsets(partitions)
        done = behind = 0
        for tp in partitions:
            mark = committed.get(tp)
            position = mark.offset if mark is not None and mark.offset >= 0 else starts[tp]
            done += position
            behind += max(ends[tp] - position, 0)
        return {"end": sum(ends.values()), "done": done, "behind": behind, "consumers": consumers}
    except Exception:
        log.debug("Couldn't read how far %s got on %s", group, topic, exc_info=True)
        return None
    finally:
        for client in (consumer, admin):
            try:
                await (client.stop() if client is consumer else client.close())
            except Exception:
                pass


async def lag(group: str, topic: str) -> int | None:
    """Messages in `topic` that `group` hasn't committed yet: for the clicks, "published but not saved".
    None if Kafka can't be asked."""
    now = await progress(group, topic)
    return None if now is None else now["behind"]
