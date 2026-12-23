"""Phase 16: clicks through Kafka (PRD FR-MQ3–MQ5, AC9, AC14, AC15, AC16; Kafka instead of RabbitMQ clicks.write).

  AC14  the click writer is stopped: 1,000 redirects all get their 302, Kafka holds 1,000 clicks; started
        again, the writer saves exactly 1,000 rows
  AC15  the writer dies after saving a batch but before telling Kafka (kill -9): exactly one row per click
  AC16  replaying 5,000 clicks it already saved changes no row counts
  FR-MQ4  Kafka down: still 302, the click waits in the buffer (CLICK_BUFFER_SIZE at most, then counted as lost)
          and is sent when Kafka is back. Kafka counts as down after an error or 3 slow sends in a row, and
          redirects skip it until the buffer's resend gets through (Module 4 lab, findings 4 and 5)
  FR-MQ5  batches of at most 200, committed to Kafka only after Postgres has them

Runs against the real local Kafka, on the test topic "snip-test-clicks" (each test starts at its end).
"""

import asyncio
import logging
import time

import pytest
from aiokafka import AIOKafkaProducer, TopicPartition
from aiokafka.errors import KafkaConnectionError, OutOfOrderSequenceNumber
from fastapi.testclient import TestClient

import config
import helpers
from helpers import api, drain_clicks, one, skip_old_clicks, sql
from main import app
from middleware.logs import QuietRepeats
from services.links import clicks
from services.messaging import kafka
from services.messaging.events import new_event

PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"


@pytest.fixture(autouse=True)
def world(monkeypatch):
    """One workspace with two links in company 1; clicks go through Kafka (redis mode); only this test's clicks."""
    sql("INSERT INTO workspaces(company_id, name, created_by) VALUES (1, 'Diwali Campaign', 2)")
    sql("INSERT INTO workspace_members(workspace_id, user_id, company_id, role, added_by) VALUES (1, 2, 1, 'coordinator', 2)")
    sql("INSERT INTO links(company_id, workspace_id, owner_id, code, destination) VALUES "
        "(1, 1, 2, 'dw', 'https://example.com/sale'), (1, 1, 2, 'lamps', 'https://example.com/lamps')")
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    skip_old_clicks()


def click(link_id: int = 1, **payload) -> bytes:
    """A click.recorded message as the redirect would send it."""
    data = {"link_id": link_id, "referrer": "direct", "device": "iOS", "country": None, "ip_hash": "a" * 32, "is_bot": False}
    return new_event("click.recorded", 1, {**data, **payload}).to_bytes()


def publish(messages: list[bytes]) -> None:
    """Puts messages straight on the test topic (as many redirects would), and waits until Kafka has them all."""
    async def run():
        producer = AIOKafkaProducer(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS, acks="all", linger_ms=5)
        await producer.start()
        try:
            for message in messages:
                await producer.send(kafka.CLICKS.full_name, message, key=b"1")
            await producer.flush()
        finally:
            await producer.stop()

    asyncio.run(run())


def waiting() -> int | None:
    return asyncio.run(clicks.waiting())


def committed_offsets() -> dict:
    async def run():
        from aiokafka.admin import AIOKafkaAdminClient
        admin = AIOKafkaAdminClient(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS)
        await admin.start()
        try:
            parts = [TopicPartition(kafka.CLICKS.full_name, p) for p in range(kafka.CLICKS.partitions)]
            return {tp: o.offset for tp, o in (await admin.list_consumer_group_offsets(kafka.click_writer_group(), partitions=parts)).items()}
        finally:
            await admin.close()

    return asyncio.run(run())


def rewind_to(offsets: dict) -> None:
    """Moves the writer's group back to earlier offsets: a replay."""
    async def run():
        from aiokafka import AIOKafkaConsumer
        consumer = AIOKafkaConsumer(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS, group_id=kafka.click_writer_group(),
                                    enable_auto_commit=False)
        await consumer.start()
        try:
            consumer.assign(list(offsets))
            await consumer.commit(offsets)
        finally:
            await consumer.stop()

    asyncio.run(run())


def writer_run(steps) -> object:
    """Starts a ClickWriter, gives it to `steps` (an async function), stops it."""
    async def run():
        writer = clicks.ClickWriter()
        await writer.start()
        try:
            return await steps(writer)
        finally:
            await writer.stop()

    return asyncio.run(run())


# ---------- AC14: the writer stopped, nothing lost ----------


def test_ac14_with_the_writer_stopped_1000_redirects_wait_in_kafka_then_become_1000_rows(monkeypatch):
    monkeypatch.setitem(helpers.KAFKA, "open", True)  # this test runs the app with a real producer
    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"testclient"})  # so the test can be 10 visitors (300/min each)
    statuses = []
    with TestClient(app) as browser:  # one event loop for all 1,000; start-up connects the producer
        for i in range(1000):
            response = browser.get("/dw", headers={"User-Agent": PHONE, "X-Forwarded-For": f"203.0.113.{i % 10 + 1}"},
                                   follow_redirects=False)
            statuses.append(response.status_code)
        health = browser.get("/health").json()
    assert statuses == [302] * 1000  # the redirect never waited for Postgres
    assert (health["click_queue"], health["click_buffer"], health["clicks_lost"]) == (1000, 0, 0)  # all in Kafka
    assert one("SELECT count(*) FROM clicks") == 0  # the writer is stopped: nothing saved yet

    assert drain_clicks() == 1000  # the writer starts again
    assert one("SELECT count(*) FROM clicks WHERE link_id = 1") == 1000  # exactly 1,000 rows
    assert one("SELECT count(DISTINCT event_id) FROM clicks") == 1000
    assert waiting() == 0


# ---------- FR-MQ5 and AC15: batches, committed after Postgres ----------


def test_the_writer_saves_at_most_200_per_batch_and_commits_after_each():
    publish([click() for _ in range(450)])

    async def three_batches(writer):
        return [await writer.run_once(2000) for _ in range(3)]

    sizes = writer_run(three_batches)
    assert sum(sizes) == 450 and max(sizes) <= 200
    assert one("SELECT count(*) FROM clicks") == 450 and waiting() == 0


def test_ac15_a_writer_killed_between_saving_and_committing_leaves_exactly_one_row_per_click(monkeypatch):
    publish([click() for _ in range(150)])

    async def save_then_die(writer):
        async def killed(*args, **kwargs):
            raise SystemExit("kill -9")  # the process is gone before it tells Kafka

        monkeypatch.setattr(writer.consumer, "commit", killed)
        with pytest.raises(SystemExit):
            await writer.run_once(2000)

    writer_run(save_then_die)
    assert one("SELECT count(*) FROM clicks") == 150  # Postgres has the batch …
    assert waiting() == 150  # … but Kafka was never told, so a new writer reads it all again

    assert drain_clicks() == 150  # read again …
    assert one("SELECT count(*) FROM clicks") == 150  # … and saved once: event_id is unique
    assert waiting() == 0


def test_if_postgres_fails_the_writer_reads_the_same_clicks_again(monkeypatch):
    publish([click() for _ in range(30)])
    real_insert = clicks._insert
    calls = []

    async def down_once(company_id, rows):
        calls.append(len(rows))
        if len(calls) == 1:
            raise ConnectionError("Postgres is restarting")
        return await real_insert(company_id, rows)

    monkeypatch.setattr(clicks, "_insert", down_once)

    async def fail_then_retry(writer):
        with pytest.raises(ConnectionError):
            await writer.run_once(2000)  # not committed: back to the last committed offset
        return await writer.drain()

    assert writer_run(fail_then_retry) == 30
    assert one("SELECT count(*) FROM clicks") == 30 and waiting() == 0


# ---------- AC16: a replay changes nothing ----------


def test_ac16_replaying_5000_saved_clicks_changes_no_row_counts():
    before = committed_offsets()
    publish([click(link_id=1 + i % 2) for i in range(5000)])
    assert drain_clicks() == 5000
    counts = sql("SELECT link_id, count(*) FROM clicks GROUP BY link_id ORDER BY link_id")
    assert [tuple(r) for r in counts] == [(1, 2500), (2, 2500)]

    rewind_to(before)  # replay: the group goes back to before those 5,000
    assert waiting() == 5000
    assert drain_clicks() == 5000  # all read again …
    assert [tuple(r) for r in sql("SELECT link_id, count(*) FROM clicks GROUP BY link_id ORDER BY link_id")] == [(1, 2500), (2, 2500)]
    assert waiting() == 0


# ---------- messages that can't be saved don't block the rest ----------


def test_one_click_postgres_refuses_is_dropped_and_the_rest_are_saved():
    publish([click(referrer="good.example"), click(referrer="poison.example"), click(referrer="fine.example")])
    sql("ALTER TABLE clicks ADD CONSTRAINT test_poison CHECK (referrer <> 'poison.example')")  # as if a bug
    try:
        assert drain_clicks() == 3  # the batch failed, so they were saved one by one, without the refused one
    finally:
        sql("ALTER TABLE clicks DROP CONSTRAINT test_poison")
    assert sorted(r[0] for r in sql("SELECT referrer FROM clicks")) == ["fine.example", "good.example"]
    assert waiting() == 0  # nothing stuck behind it


def test_a_broken_message_is_skipped_and_the_rest_are_saved():
    publish([click(), b"{not json", new_event("user.invited", 1).to_bytes(), click(ip_hash="not-a-hash"), click()])
    assert drain_clicks() == 5
    assert one("SELECT count(*) FROM clicks") == 2 and waiting() == 0


# ---------- FR-MQ4: Kafka down ----------


def test_with_kafka_down_the_visitor_gets_the_302_and_the_click_waits_in_the_buffer():
    # The autouse fixture keeps the producer away (as if Kafka were down) until drain_clicks().
    for _ in range(3):
        assert api().get("/dw", follow_redirects=False).status_code == 302
    health = api().get("/health").json()
    assert (health["click_buffer"], health["clicks_lost"]) == (3, 0)
    assert one("SELECT count(*) FROM clicks") == 0
    assert drain_clicks() == 3  # Kafka is back: the buffer is sent, the writer saves them
    assert one("SELECT count(*) FROM clicks") == 3 and len(clicks.BUFFER) == 0


def test_when_the_buffer_is_full_a_click_is_lost_and_counted(monkeypatch):
    monkeypatch.setattr(config, "CLICK_BUFFER_SIZE", 2)
    for _ in range(5):
        assert api().get("/dw", follow_redirects=False).status_code == 302  # still a 302 (FR-R6)
    health = api().get("/health").json()
    assert (health["click_buffer"], health["clicks_lost"]) == (2, 3)
    assert drain_clicks() == 2 and one("SELECT count(*) FROM clicks") == 2


class FakeProducer:
    """Stands in for the producer: each send does what the next item of `plan` says ("ok", "slow" or an error
    to raise; the last item repeats). `tries` counts the sends that reached it."""

    def __init__(self, *plan):
        self.plan, self.tries = list(plan), 0

    async def send_and_wait(self, *args, **kwargs):
        self.tries += 1
        step = self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]
        if step == "slow":
            await asyncio.sleep(1)  # longer than KAFKA_SEND_TIMEOUT_MS
        elif isinstance(step, Exception):
            raise step


def use(monkeypatch, fake: FakeProducer) -> None:
    monkeypatch.setattr(config, "KAFKA_SEND_TIMEOUT_MS", 50)

    async def producer():
        return fake

    monkeypatch.setattr(kafka, "producer", producer)


def a_click():
    return new_event("click.recorded", 1, {"link_id": 1})


def test_three_slow_sends_in_a_row_make_the_next_redirects_skip_kafka(monkeypatch):
    fake = FakeProducer("slow")
    use(monkeypatch, fake)

    async def five_clicks():
        return [await clicks.send(a_click()) for _ in range(5)]

    assert asyncio.run(five_clicks()) == [False] * 5  # none confirmed in time: they go to the buffer
    assert fake.tries == 3  # after 3 slow ones in a row, Kafka is skipped (KAFKA_RETRY_SECONDS) instead of waited for


def test_a_slow_send_now_and_then_never_makes_redirects_skip_kafka(monkeypatch):
    # Module 4 lab, finding 4: under full load one confirmation sometimes took longer than 200 ms while Kafka was
    # fine. That used to mark Kafka down, so every click of the next second went to the buffer, which overflowed.
    fake = FakeProducer("slow", "ok", "slow", "slow", "ok", "slow", "ok")
    use(monkeypatch, fake)

    async def seven_clicks():
        sent = [await clicks.send(a_click()) for _ in range(7)]
        return sent, kafka.is_marked_down()

    sent, down = asyncio.run(seven_clicks())
    assert sent == [False, True, False, False, True, False, True] and not down
    assert fake.tries == 7  # every redirect tried Kafka: never more than 2 slow in a row


def test_an_error_from_kafka_makes_the_next_redirects_skip_it_at_once(monkeypatch):
    fake = FakeProducer(KafkaConnectionError())
    use(monkeypatch, fake)

    async def three_clicks():
        return [await clicks.send(a_click()) for _ in range(3)]

    assert asyncio.run(three_clicks()) == [False] * 3
    assert fake.tries == 1


def test_while_kafka_is_still_down_the_buffers_resend_never_lets_redirects_wait_on_it(monkeypatch):
    # Module 4 lab, finding 5: the resend used to lift the "down" mark before trying Kafka, so for the 200 ms it
    # waited, every new redirect waited on Kafka too (p95 11 ms → 202 ms during the outage). Now the mark stays
    # until a resend gets through.
    fake = FakeProducer(KafkaConnectionError(), "slow")
    use(monkeypatch, fake)

    async def outage():
        await clicks.send(a_click())  # Kafka said no: marked down, the click is buffered
        clicks.BUFFER.append(a_click())

        async def visitor():
            await asyncio.sleep(0.01)  # arrives while the resend is waiting on Kafka
            started = time.monotonic()
            return await clicks.send(a_click()), time.monotonic() - started

        resent, (sent, took) = await asyncio.gather(clicks.flush_buffer(), visitor())
        return resent, sent, took, kafka.is_marked_down()

    resent, sent, took, down = asyncio.run(outage())
    assert (resent, sent, down) == (0, False, True)  # the resend failed; the visitor's send was skipped (to the buffer)
    assert took < 0.02  # without waiting on Kafka
    assert fake.tries == 2  # the first send and the resend; the visitor never tried
    assert len(clicks.BUFFER) == 1


def test_once_the_buffers_resend_gets_through_redirects_use_kafka_again(monkeypatch):
    fake = FakeProducer(KafkaConnectionError(), "ok")
    use(monkeypatch, fake)

    async def recovery():
        await clicks.send(a_click())  # marked down
        clicks.BUFFER.extend([a_click(), a_click()])
        skipped = await clicks.send(a_click())  # still marked down: skipped
        resent = await clicks.flush_buffer()  # Kafka is back: the resend gets through and lifts the mark
        return skipped, resent, kafka.is_marked_down(), await clicks.send(a_click())

    assert asyncio.run(recovery()) == (False, 2, False, True)
    assert fake.tries == 4 and len(clicks.BUFFER) == 0


def test_aiokafka_repeats_are_shown_once_a_minute_with_how_many_were_hidden():
    now = [0.0]
    quiet = QuietRepeats(seconds=60, clock=lambda: now[0])

    def line(name, msg="Unable connect to node with id %s: %s"):
        return logging.LogRecord(name, logging.ERROR, __file__, 1, msg, (1, "refused"), None)

    shown = [quiet.filter(line("aiokafka.conn")) for _ in range(1000)]
    assert shown.count(True) == 1  # one of the 1,000 reconnect lines
    assert quiet.filter(line("aiokafka.client", "Unable to update metadata from %s"))  # another kind: shown
    assert all(quiet.filter(line("snip.services.links.clicks", "Click buffer full (%d)")) for _ in range(5))  # ours: all
    now[0] = 61
    record = line("aiokafka.conn")
    assert quiet.filter(record)
    assert record.getMessage() == "Unable connect to node with id 1: refused (999 more like this in the last 60 s, not shown)"


def test_a_producer_kafka_refuses_for_good_is_replaced_by_a_new_one(monkeypatch):
    # Found by the Module 4 Kafka drill (AC24): after a broker restart, aiokafka's producer can be refused for good
    # (OutOfOrderSequenceNumber; kafka.BROKEN says why). Before the fix, every later click of that API process was
    # lost. Now the click goes to the buffer, the producer is replaced, and the next try sends with a new one.
    made = []

    class Producer:
        def __init__(self, **settings):
            self.refused = not made  # the first producer is refused for good, as after the restart
            self.stopped = False
            made.append(self)

        async def start(self):
            pass

        async def stop(self):
            self.stopped = True

        async def send_and_wait(self, *args, **kwargs):
            if self.refused:
                raise OutOfOrderSequenceNumber()

    monkeypatch.setattr(kafka, "AIOKafkaProducer", Producer)
    monkeypatch.setitem(helpers.KAFKA, "open", True)  # the real kafka.producer(), building the fake producers

    async def two_tries():
        first = await clicks.send(new_event("click.recorded", 1, {"link_id": 1}))
        await asyncio.sleep(0.05)  # the refused producer is stopped in the background
        visitor = await clicks.send(new_event("click.recorded", 1, {"link_id": 1}))  # marked down: skipped
        producers_by_then = len(made)  # the visitor didn't start the new producer (that could take seconds)
        # What the buffer's flush does every second: try Kafka again, though it's marked down.
        second = await clicks.send(new_event("click.recorded", 1, {"link_id": 1}), resend=True)
        await kafka.close_kafka()
        return first, visitor, producers_by_then, second

    assert asyncio.run(two_tries()) == (False, False, 1, True)  # refused: buffered; then sent by the new producer
    assert len(made) == 2 and made[0].stopped


def test_while_a_producer_starts_other_sends_buffer_instead_of_starting_a_second_one(monkeypatch):
    made = []

    class SlowStart:
        def __init__(self, **settings):
            made.append(self)

        async def start(self):
            await asyncio.sleep(0.1)

        async def stop(self):
            pass

    monkeypatch.setattr(kafka, "AIOKafkaProducer", SlowStart)
    monkeypatch.setitem(helpers.KAFKA, "open", True)

    async def five_at_once():
        got = await asyncio.gather(*(kafka.producer() for _ in range(5)))
        await kafka.close_kafka()
        return got

    got = asyncio.run(five_at_once())
    assert len(made) == 1  # one producer started; the other four callers got None (their clicks wait in the buffer)
    assert [p is made[0] for p in got] == [True, False, False, False, False]


def test_health_shows_clicks_waiting_in_kafka():
    publish([click() for _ in range(3)])
    health = api().get("/health").json()
    assert (health["redirects"], health["click_queue"], health["click_buffer"]) == ("redis", 3, 0)
    drain_clicks()
    assert api().get("/health").json()["click_queue"] == 0
