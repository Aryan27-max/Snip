"""Phase 15: the messaging foundations (PRD FR-MQ1, MQ2, MQ7, ID1, ID3).

  1. The envelope: every message has event_id (ULID), type, company_id, occurred_at, payload    (FR-MQ2)
  2. processed_events: a consumer does an event's work once, however often it arrives            (FR-ID1, ID3)
  3. RabbitMQ: the topology is declared in code, twice is fine; events reach the right queues     (FR-MQ1)
  4. The consumer: duplicates skipped, failures retried, then a .dlq with the reason             (FR-ID1, MQ7)
  5. Kafka: the clicks topic is created in code, once

Runs against the real local brokers: RabbitMQ vhost "snip_test" and Kafka topics named "snip-test-*".
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from aio_pika import Message
from aiokafka.admin import AIOKafkaAdminClient
from aiokafka.admin.config_resource import ConfigResource, ConfigResourceType
from sqlalchemy import text

import config

from database.tenant import SYSTEM
from helpers import as_app, one, sql
from services.messaging import kafka, rabbit
from services.messaging.events import BadEvent, Event, new_event
from services.messaging.processed_events import forget_old, handle_once

COMPANY = 1


# ---------- 1. The envelope ----------


def test_a_new_event_has_every_envelope_field():
    event = new_event("link.shared", COMPANY, {"link_id": 12})
    assert len(event.event_id) == 26 and event.type == "link.shared" and event.company_id == COMPANY
    assert event.occurred_at.tzinfo is not None and event.payload == {"link_id": 12}
    assert new_event("link.shared", COMPANY).event_id != event.event_id  # a fresh id each time


def test_an_event_survives_the_wire_unchanged():
    event = new_event("user.invited", COMPANY, {"user_id": 7, "email": "a@b.in"})
    assert Event.from_bytes(event.to_bytes()) == event


def test_ulids_sort_by_time():
    first = new_event("a.b", COMPANY)
    second = new_event("a.b", COMPANY)
    assert first.event_id[:10] <= second.event_id[:10]  # the first 10 characters are the time


@pytest.mark.parametrize("body", [
    b"not json",
    b'{"type": "a.b", "company_id": 1, "occurred_at": "2026-12-22T00:00:00Z", "payload": {}}',  # no event_id
    b'{"event_id": "not-a-ulid-not-a-ulid-12345", "type": "a.b", "company_id": 1, "occurred_at": "2026-12-22T00:00:00Z"}',
    b'{"event_id": "01JFQ3Z8K2V7X9ABCDEFGHJKMN", "type": "Bad Type", "company_id": 1, "occurred_at": "2026-12-22T00:00:00Z"}',
    b'{"event_id": "01JFQ3Z8K2V7X9ABCDEFGHJKMN", "type": "a.b", "company_id": 1, "occurred_at": "2026-12-22T00:00:00"}',  # no zone
    b'{"event_id": "01JFQ3Z8K2V7X9ABCDEFGHJKMN", "type": "a.b", "company_id": 1, "occurred_at": "2026-12-22T00:00:00Z", "x": 1}',
])
def test_anything_that_isnt_an_event_is_refused(body):
    with pytest.raises(BadEvent):
        Event.from_bytes(body)


# ---------- 2. processed_events: the work happens once ----------


def test_the_same_event_twice_does_the_work_once():
    event = new_event("user.invited", COMPANY)
    runs = []

    async def work(db, ev):
        runs.append(ev.event_id)

    async def twice():
        return await handle_once("email", event, work), await handle_once("email", event, work)

    assert asyncio.run(twice()) == (True, False)
    assert runs == [event.event_id]
    assert one("SELECT count(*) FROM processed_events WHERE event_id = :e", e=event.event_id) == 1


def test_each_consumer_handles_the_event_once_for_itself():
    event = new_event("link.shared", COMPANY)

    async def work(db, ev):
        pass

    async def both():
        return await handle_once("email", event, work), await handle_once("audit", event, work)

    assert asyncio.run(both()) == (True, True)  # the email worker and the audit worker each did it


def test_failed_work_is_rolled_back_with_its_mark_so_a_retry_can_do_it():
    event = new_event("user.invited", COMPANY)

    async def broken(db, ev):
        await db.execute(text("SELECT 1"))  # it did something in the transaction before failing
        raise RuntimeError("SMTP said no")

    async def fine(db, ev):
        pass

    with pytest.raises(RuntimeError):
        asyncio.run(handle_once("email", event, broken))
    assert one("SELECT count(*) FROM processed_events") == 0  # not remembered as done
    assert asyncio.run(handle_once("email", event, fine)) is True


def test_two_copies_of_a_consumer_at_once_still_do_the_work_once():
    """FR-ID3: the primary key lets one copy insert the mark; the other waits for it, then sees a duplicate."""
    event = new_event("user.invited", COMPANY)
    runs = []

    async def slow(db, ev):
        runs.append(1)
        await asyncio.sleep(0.3)  # hold the transaction open while the other copy tries

    async def race():
        return await asyncio.gather(handle_once("email", event, slow), handle_once("email", event, slow))

    assert sorted(asyncio.run(race())) == [False, True]
    assert runs == [1]


def test_work_runs_as_system_inside_the_events_company():
    seen = []

    async def work(db, ev):
        seen.append((await db.execute(text("SELECT snip_company(), snip_role()"))).one())

    asyncio.run(handle_once("audit", new_event("link.created", 2), work))
    assert seen == [(2, SYSTEM)]


def test_people_cant_see_processed_events_only_the_system_can():
    async def nothing(db, ev):
        pass

    asyncio.run(handle_once("audit", new_event("link.created", COMPANY), nothing))
    assert as_app("SELECT count(*) FROM processed_events", company=COMPANY, user=1, role="admin")[0][0] == 0
    assert as_app("SELECT count(*) FROM processed_events", company=COMPANY, role=SYSTEM)[0][0] == 1
    assert as_app("SELECT count(*) FROM processed_events", company=2, role=SYSTEM)[0][0] == 0


def test_the_clean_up_forgets_old_marks_only():
    sql("INSERT INTO processed_events(consumer, event_id, company_id, processed_at) VALUES "
        "('email', '01JFQ3Z8K2V7X9ABCDEFGHJKM1', 1, now() - interval '31 days'), "
        "('email', '01JFQ3Z8K2V7X9ABCDEFGHJKM2', 1, now() - interval '1 day')")

    async def clean():
        from database.db import SessionLocal
        from database.tenant import use_context
        async with SessionLocal() as db:
            await use_context(db, COMPANY, None, SYSTEM)
            removed = await forget_old(db)
            await db.commit()
            return removed

    assert asyncio.run(clean()) == 1
    assert [r[0] for r in sql("SELECT event_id FROM processed_events")] == ["01JFQ3Z8K2V7X9ABCDEFGHJKM2"]


# ---------- 3. RabbitMQ: the topology ----------

TEST_QUEUE = rabbit.WorkQueue("test.work", retry_seconds=(1,))  # one quick retry, then test.work.dlq


async def _purge(*names: str) -> None:
    channel = await (await rabbit.connection()).channel()
    for name in names:
        await (await channel.get_queue(name, ensure=False)).purge()
    await channel.close()


async def _depth(name: str) -> int:
    channel = await (await rabbit.connection()).channel()
    queue = await channel.declare_queue(name, passive=True)  # passive: fails if it doesn't exist
    await channel.close()
    return queue.declaration_result.message_count


def test_the_topology_is_declared_in_code_and_declaring_again_changes_nothing():
    async def go():
        await rabbit.declare_topology()
        await rabbit.declare_topology()  # a restart: same settings, no error
        names = [q.name for q in rabbit.QUEUES] + [q.dlq for q in rabbit.QUEUES]
        names += [r for q in rabbit.QUEUES for r in q.retry_queues] + [w.name for w in rabbit.WAIT_QUEUES]
        depths = {name: await _depth(name) for name in names}
        await rabbit.close_rabbit()
        return depths

    depths = asyncio.run(go())
    assert {"email.send", "email.send.dlq", "email.send.retry.10s", "email.send.retry.1m", "email.send.retry.10m",
            "notify.inapp", "audit.write", "reports.build", "trash.erase", "trash.erase.wait"} <= set(depths)


def test_an_event_reaches_every_queue_bound_to_its_type():
    async def go():
        await rabbit.declare_topology()
        await _purge("email.send", "audit.write", "notify.inapp")
        await rabbit.publish(new_event("user.invited", COMPANY))  # # → audit only: the API queues the email itself
        await rabbit.publish(new_event("link.shared", COMPANY))  # #.shared → notifications; # → audit
        await asyncio.sleep(0.2)
        depths = {name: await _depth(name) for name in ("email.send", "audit.write", "notify.inapp")}
        await _purge("email.send", "audit.write", "notify.inapp")
        await rabbit.close_rabbit()
        return depths

    assert asyncio.run(go()) == {"email.send": 0, "audit.write": 2, "notify.inapp": 1}


def test_declaring_removes_the_bindings_an_older_version_made():
    """Phases 15–19 bound email.send to user.*, password.* and report.ready; a declare only ever adds, so
    declare_topology() takes them away (Phase 20: emails are never sent from business events)."""
    async def go():
        await rabbit.declare_topology()
        channel = await (await rabbit.connection()).channel()
        email = await channel.get_queue("email.send", ensure=False)
        await email.bind(rabbit.EVENTS, routing_key="user.*")  # as an older version left it
        await rabbit.declare_topology()
        await _purge("email.send", "audit.write")
        await rabbit.publish(new_event("user.invited", COMPANY))
        await asyncio.sleep(0.2)
        depths = await _depth("email.send"), await _depth("audit.write")
        await _purge("email.send", "audit.write")
        await channel.close()
        await rabbit.close_rabbit()
        return depths

    assert asyncio.run(go()) == (0, 1)


# ---------- 4. The consumer: once, retried, then dead ----------


async def _run_consumer(work, publish_bodies: list, settle: float) -> dict:
    """Declares test.work, sends the given messages, runs one consumer for `settle` seconds, then reports."""
    channel = await (await rabbit.connection()).channel(publisher_confirms=True)
    await rabbit.declare_queue(channel, TEST_QUEUE)
    await _purge(TEST_QUEUE.name, TEST_QUEUE.dlq, *TEST_QUEUE.retry_queues)
    for body in publish_bodies:
        await channel.default_exchange.publish(Message(body, delivery_mode=2), routing_key=TEST_QUEUE.name)

    stop = asyncio.Event()
    task = asyncio.create_task(rabbit.consume(TEST_QUEUE, "test", work, stop))
    await asyncio.sleep(settle)
    stop.set()
    await task

    dead = []
    dlq = await channel.get_queue(TEST_QUEUE.dlq, ensure=False)
    while (message := await dlq.get(fail=False)) is not None:
        dead.append(message.headers)
        await message.ack()
    report = {"left": await _depth(TEST_QUEUE.name), "waiting_retry": await _depth(TEST_QUEUE.retry_queues[0]), "dead": dead}
    await channel.close()
    await rabbit.close_rabbit()
    return report


def test_a_message_delivered_twice_is_worked_once_and_both_copies_are_acked():
    event = new_event("user.invited", COMPANY)
    runs = []

    async def work(db, ev):
        runs.append(ev.event_id)

    report = asyncio.run(_run_consumer(work, [event.to_bytes(), event.to_bytes()], settle=1.0))
    assert runs == [event.event_id]
    assert report == {"left": 0, "waiting_retry": 0, "dead": []}


def test_a_failing_message_is_retried_then_lands_in_the_dlq_with_the_reason():
    event = new_event("user.invited", COMPANY)
    tries = []

    async def always_fails(db, ev):
        tries.append(1)
        raise ConnectionRefusedError("Mailpit is down")

    report = asyncio.run(_run_consumer(always_fails, [event.to_bytes()], settle=2.5))  # retry waits 1 s
    assert len(tries) == 2  # the first try and one retry (TEST_QUEUE has one retry step)
    assert report["left"] == 0 and report["waiting_retry"] == 0
    assert len(report["dead"]) == 1
    assert report["dead"][0]["x-failure-reason"] == "ConnectionRefusedError: Mailpit is down"
    assert report["dead"][0]["x-attempt"] == 1
    assert one("SELECT count(*) FROM processed_events") == 0  # never remembered as done


def test_a_message_that_fails_once_succeeds_on_its_retry():
    event = new_event("user.invited", COMPANY)
    tries = []

    async def fails_first(db, ev):
        tries.append(1)
        if len(tries) == 1:
            raise TimeoutError("slow SMTP")

    report = asyncio.run(_run_consumer(fails_first, [event.to_bytes()], settle=2.5))
    assert len(tries) == 2
    assert report == {"left": 0, "waiting_retry": 0, "dead": []}
    assert one("SELECT count(*) FROM processed_events WHERE event_id = :e", e=event.event_id) == 1


def test_a_broken_message_goes_straight_to_the_dlq():
    async def work(db, ev):
        raise AssertionError("never called")

    report = asyncio.run(_run_consumer(work, [b"{not an event"], settle=0.8))
    assert len(report["dead"]) == 1 and report["dead"][0]["x-failure-reason"].startswith("BadEvent")


# ---------- 5. Kafka ----------


def test_the_clicks_topic_is_created_once_in_code():
    async def go():
        await kafka.declare_topics()  # may create it (first run) or find it
        again = await kafka.declare_topics()  # now it's there: nothing to do
        return again, await kafka.kafka_ok()

    again, ok = asyncio.run(go())
    assert again == [] and ok is True
    assert kafka.CLICKS.full_name == "snip-test-clicks"  # the test run's own topic


def test_clicks_topic_has_three_partitions_and_seven_days():
    async def go():
        await kafka.declare_topics()
        admin = AIOKafkaAdminClient(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS)
        await admin.start()
        try:
            [described] = await admin.describe_topics([kafka.CLICKS.full_name])
            configs = await admin.describe_configs([ConfigResource(ConfigResourceType.TOPIC, kafka.CLICKS.full_name)])
            return described, configs
        finally:
            await admin.close()

    described, configs = asyncio.run(go())
    assert len(described["partitions"]) == 3
    retention = {c[0]: c[1] for c in configs[0].resources[0][4]}["retention.ms"]
    assert retention == str(7 * 24 * 3600 * 1000)


def test_an_events_time_is_kept_in_utc():
    event = Event(event_id=new_event("a.b", 1).event_id, type="a.b", company_id=1,
                  occurred_at=datetime(2026, 12, 22, 11, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))))
    assert event.occurred_at == datetime(2026, 12, 22, 5, 30, tzinfo=timezone.utc)
