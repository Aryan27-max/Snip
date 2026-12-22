"""Phase 22: the System health page (PRD FR-OPS1) and its warnings (FR-OPS2). services/admin/system_health.py.

The page reads the test vhost's queues from RabbitMQ's management API and the test topic from Kafka, for real.
RabbitMQ refreshes those numbers every few seconds, so a test that changes a queue waits until the page shows it
(at most 20 s). The "growing" rule is tested on made-up samples: waiting 5 real minutes would prove nothing more.
"""

import asyncio
import json
import time

import aio_pika
import pytest

import config
import helpers
from database.redis import close_redis, redis
from helpers import api, as_user, outbox_events, sql
from services.admin import audit, system_health
from services.messaging import kafka, outbox, rabbit
from services.notify import notifications
from services.messaging.processed_events import handle_once

RIYA, MEERA, OLGA = 1, 2, 4  # Riya: admin of Snip Test Co (sniptest.in); Olga: admin of Other Co


@pytest.fixture
def operator(monkeypatch):
    """Snip Test Co is the company that runs Snip: its admins see System health and get its warnings."""
    monkeypatch.setattr(config, "OPS_COMPANY_DOMAIN", "sniptest.in")


def run(steps):
    """Async steps in one event loop; RabbitMQ and Redis are closed after."""
    async def go():
        try:
            return await steps()
        finally:
            await rabbit.close_rabbit()
            await close_redis()

    return asyncio.run(go())


async def _purge_everything() -> None:
    channel = await (await rabbit.connection()).channel()
    for name in [n for q in rabbit.QUEUES for n in (q.name, q.dlq, *q.retry_queues)] + [w.name for w in rabbit.WAIT_QUEUES]:
        await (await channel.get_queue(name, ensure=False)).purge()
    await channel.close()


@pytest.fixture
def broker():
    """The test vhost's queues, declared and empty before and after the test (and the test click topic made)."""
    async def clean():
        await rabbit.declare_topology()
        await _purge_everything()
        await kafka.declare_topics()

    run(clean)
    yield
    run(clean)


def put(queue: str, count: int) -> None:
    """`count` messages straight into a queue of the test vhost (what they say doesn't matter: only counts are read)."""
    async def steps():
        channel = await (await rabbit.connection()).channel()
        for _ in range(count):
            await channel.default_exchange.publish(aio_pika.Message(b"{}", delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
                                                   routing_key=queue)
        await channel.close()

    run(steps)


def page_when(ready, seconds: float = 20) -> dict:
    """The page as Riya, asked again every second until ready(page) (RabbitMQ's numbers lag a few seconds)."""
    deadline = time.monotonic() + seconds
    while True:
        response = api().get("/admin/system-health", headers=as_user(RIYA))
        assert response.status_code == 200, response.text
        if ready(response.json()) or time.monotonic() > deadline:
            return response.json()
        time.sleep(1)


def row(page: dict, name: str) -> dict:
    return next(r for r in page["queues"] if r["name"] == name)


# ---------- Who sees it ----------


def test_only_the_admins_of_the_company_that_runs_snip_see_system_health(operator, monkeypatch):
    assert api().get("/admin/system-health", headers=as_user(RIYA)).status_code == 200
    other_company = api().get("/admin/system-health", headers=as_user(OLGA))
    assert (other_company.status_code, other_company.json()["error"]) == (403, "NOT_SNIP_OPERATOR")
    coordinator = api().get("/admin/system-health", headers=as_user(MEERA))
    assert (coordinator.status_code, coordinator.json()["error"]) == (403, "FORBIDDEN_ROLE")
    assert api().get("/admin/system-health").status_code == 401

    def flag(who):  # what the frontend reads to show the menu entry
        return api().get("/auth/me", headers=as_user(who)).json()["user"]["system_health"]

    assert (flag(RIYA), flag(OLGA), flag(MEERA)) == (True, False, False)
    monkeypatch.setattr(config, "OPS_COMPANY_DOMAIN", "")  # not set: nobody
    assert api().get("/admin/system-health", headers=as_user(RIYA)).json()["error"] == "NOT_SNIP_OPERATOR"
    assert flag(RIYA) is False


def test_only_the_operators_admins_can_choose_how_system_warnings_reach_them(operator):
    riya = api().get("/notifications/prefs", headers=as_user(RIYA)).json()["prefs"]
    assert [(p["event_type"], p["in_app"], p["email"]) for p in riya] == [("invite.expiring", True, False),
                                                                          ("system.warning", True, True)]
    olga = api().get("/notifications/prefs", headers=as_user(OLGA)).json()["prefs"]
    assert [p["event_type"] for p in olga] == ["invite.expiring"]
    refused = api().put("/notifications/prefs", headers=as_user(OLGA),
                        json={"event_type": "system.warning", "in_app": False, "email": False})
    assert (refused.status_code, refused.json()["error"]) == (422, "UNKNOWN_NOTIFICATION")


# ---------- FR-OPS1: what it shows ----------


def test_the_page_shows_every_queue_its_dead_letters_and_what_waits_for_a_worker(broker, operator):
    put("audit.write.dlq", 3)
    put("reports.build", 2)  # no worker runs in the tests: they wait
    page = page_when(lambda p: p["totals"]["dead_letters"] == 3 and row(p, "reports.build")["ready"] == 2)

    assert (page["rabbitmq"], page["kafka"], page["worker"], page["fresh"]) == ("active", "active", "not running", False)
    assert [r["name"] for r in page["queues"]] == ["clicks", *system_health.WORK]  # the clicks first: the PRD's clicks.write
    audit_row, reports_row = row(page, "audit.write"), row(page, "reports.build")
    assert (audit_row["dead_letters"], audit_row["state"]) == (3, {"tone": "warning", "text": "3 dead letters"})
    assert (reports_row["ready"], reports_row["unacked"], reports_row["consumers"], reports_row["retrying"]) == (2, 0, 0, 0)
    assert reports_row["state"] == {"tone": "waiting", "text": "Waiting for a worker"}
    assert row(page, "email.send")["state"] == {"tone": "idle", "text": "No consumer"}
    assert [(w["key"], w["title"]) for w in page["warnings"]] == [("dead_letters:audit.write", "3 messages failed for good in audit.write")]
    assert page["totals"]["consumers"] == 0

    every = {q["name"]: q for q in page["all_queues"]}
    expected = {n for q in rabbit.QUEUES for n in (q.name, q.dlq, *q.retry_queues)} | {w.name for w in rabbit.WAIT_QUEUES}
    assert expected <= set(every)  # every queue of the topology, each with its kind
    assert (every["audit.write.dlq"]["role"], every["email.send.retry.10s"]["role"], every["trash.erase.wait"]["role"],
            every["later.due"]["role"]) == ("dead letters", "retry", "wait", "work")
    clicks = row(page, "clicks")
    assert clicks["broker"] == "kafka" and isinstance(clicks["ready"], int) and clicks["dead_letters"] is None


def test_the_chart_and_the_click_rates_come_from_the_workers_samples(broker, operator):
    now = time.time()
    for ago, end, done in ((20, 1000, 900), (10, 1600, 1500), (0, 2200, 2000)):  # 60 clicks a second in, 50 saved
        run(lambda ago=ago, end=end, done=done: system_health.store(
            {"at": now - ago, "queues": {}, "clicks": {"end": end, "done": done, "behind": end - done, "consumers": 1}}))
    page = api().get("/admin/system-health", headers=as_user(RIYA)).json()
    assert page["fresh"] is True  # the worker's newest sample, not a fresh look
    assert [value for _, value in page["chart"]["points"]] == [100, 100, 200]  # oldest first
    clicks = row(page, "clicks")
    assert (clicks["ready"], clicks["in"], clicks["acked"], clicks["consumers"]) == (200, 60.0, 50.0, 1)
    assert page["totals"]["in"] == 60.0 and page["totals"]["consumers"] == 1


def test_the_worker_samples_once_per_interval_and_keeps_the_last_hour(broker, monkeypatch):
    run(system_health.watch)
    run(system_health.watch)  # a moment later (another worker, say): the lock says a sample was just taken
    [kept] = run(system_health.history)
    assert set(kept["depth"]) == set(system_health.WORK) and kept["clicks"]["behind"] >= 0
    latest = json.loads(run(lambda: redis().get(system_health.LATEST_KEY)))
    assert set(latest) == {"at", "queues", "clicks"} and latest["queues"]["email.send"]["consumers"] == 0

    monkeypatch.setattr(config, "HEALTH_HISTORY_MINUTES", 2)  # 2 minutes of one sample every 30 s: 4 kept
    monkeypatch.setattr(config, "HEALTH_SAMPLE_SECONDS", 30)
    for at in range(6):
        run(lambda at=at: system_health.store({"at": at, "queues": None, "clicks": None}))
    assert [entry["at"] for entry in run(system_health.history)] == [5, 4, 3, 2]


# ---------- FR-OPS2: warnings ----------


def samples(depth, *, name: str = "notify.inapp", minutes: int = 5, every: int = 10, now: float = 1_000_000.0) -> list[dict]:
    """The history the worker would keep: one sample every `every` s for `minutes` minutes, newest first.
    depth(seconds_ago) is the queue's depth then (None: no sample then)."""
    history = []
    for ago in range(0, minutes * 60 + 1, every):
        value = depth(ago)
        if value is not None:
            clicks = {"end": 0, "done": 0, "behind": value, "consumers": 1} if name == "clicks" else None
            history.append({"at": now - ago, "depth": {} if name == "clicks" else {name: value}, "clicks": clicks})
    return history


def warns(history: list[dict]) -> list[str]:
    return [w["key"] for w in system_health.assess({"at": 1_000_000.0, "queues": {}, "clicks": None}, history)]


def test_a_queue_deeper_at_every_minute_mark_for_5_minutes_is_growing():
    assert warns(samples(lambda ago: 1000 - ago)) == ["growing:notify.inapp"]  # 700 → 760 → … → 1000
    assert warns(samples(lambda ago: 10 + 4 * (300 - ago), name="clicks")) == ["growing:clicks"]  # the click lag
    # Ups and downs between the minute marks don't matter: only the marks are compared.
    assert warns(samples(lambda ago: (300 - ago) + (90 if ago % 60 else 0))) == ["growing:notify.inapp"]
    [warning] = system_health.assess({"at": 1_000_000.0, "queues": {}, "clicks": None}, samples(lambda ago: 1000 - ago))
    assert warning["title"] == "Notifications kept growing for 5 minutes"
    assert warning["text"].startswith("700 → 760 → 820 → 880 → 940 → 1,000 messages waiting")


def test_a_dip_a_flat_queue_a_gap_or_too_little_history_isnt_growing():
    assert warns(samples(lambda ago: 500 if ago == 120 else 1000 - ago)) == []  # lower at one mark
    assert warns(samples(lambda ago: 50)) == []  # stuck, not growing (Consumers says why)
    assert warns(samples(lambda ago: None if 110 <= ago <= 130 else 1000 - ago)) == []  # no sample at a mark
    assert warns(samples(lambda ago: 1000 - ago, minutes=4)) == []  # only 4 minutes known yet
    # Queues that hold messages on purpose are never "growing": 30-day erases pile up in trash.erase.wait.
    assert warns(samples(lambda ago: 1000 - ago, name="trash.erase.wait")) == []


def test_a_warning_tells_the_operators_admins_once_while_it_lasts(operator):
    found = system_health.assess({"at": 1.0, "clicks": None, "queues": {
        "email.send.dlq": {"ready": 2, "unacked": 0, "consumers": 0, "in": 0, "acked": 0, "state": "running"}}}, [])
    assert [w["key"] for w in found] == ["dead_letters:email.send"]
    assert run(lambda: system_health.tell(found)) == 1
    assert run(lambda: system_health.tell(found)) == 0  # still on: no second notice
    [event] = outbox_events("system.warning")
    assert event.company_id == 1  # Snip Test Co: the company that runs Snip
    assert {k: event.payload[k] for k in ("actor_id", "target", "kind", "queue", "count")} == {
        "actor_id": None, "target": "queue:email.send.dlq", "kind": "dead_letters", "queue": "email.send.dlq", "count": 2}
    assert 3500 < run(lambda: redis().ttl(system_health.TOLD_KEY + "dead_letters:email.send")) <= 3600

    # The notification worker: Riya, the admin, reads it in the app and gets an email (the default). Nobody else.
    assert asyncio.run(handle_once(notifications.CONSUMER, event, notifications.deliver))
    assert sql("SELECT user_id, type, title, link FROM notifications") == [
        (RIYA, "system.warning", "2 messages failed for good in email.send", "/admin/system")]
    assert [e.payload["to"] for e, _ in helpers.OUTBOX if e.payload["template"] == "notice"] == ["riya@sniptest.in"]

    # It cleared, and the quiet hour is over (its key expired): the next time it's on, it's told again.
    run(lambda: redis().delete(system_health.TOLD_KEY + "dead_letters:email.send"))
    assert run(lambda: system_health.tell(found)) == 1
    assert len(outbox_events("system.warning")) == 2


def test_a_warning_reaches_notify_and_the_audit_log_through_rabbitmq(broker, operator):
    found = system_health.assess({"at": 1.0, "clicks": None, "queues": {
        "reports.build.dlq": {"ready": 1, "unacked": 0, "consumers": 0, "in": 0, "acked": 0, "state": "running"}}}, [])
    run(lambda: system_health.tell(found))
    assert run(outbox.relay_once) == 1  # the worker's relay: outbox → snip.events (routing key system.warning)

    async def listeners():
        channel = await (await rabbit.connection()).channel(publisher_confirms=True)
        done = []
        for queue, consumer, work in ((notifications.QUEUE, notifications.CONSUMER, notifications.deliver),
                                      (audit.QUEUE, audit.CONSUMER, audit.write)):
            source = await channel.get_queue(queue.name, ensure=False)
            while (message := await source.get(no_ack=False, fail=False)) is not None:
                done.append((queue.name, await rabbit.handle(channel, queue, consumer, work, message)))
        await channel.close()
        return done

    assert run(listeners) == [("notify.inapp", "done"), ("audit.write", "done")]
    assert sql("SELECT user_id, title FROM notifications") == [(RIYA, "1 message failed for good in reports.build")]
    assert sql("SELECT company_id, event, actor_id, target FROM audit_log") == [(1, "system.warning", None, "queue:reports.build.dlq")]


def test_with_no_operator_company_a_warning_is_only_logged():
    found = system_health.assess({"at": 1.0, "clicks": None, "queues": {
        "audit.write.dlq": {"ready": 1, "unacked": 0, "consumers": 0, "in": 0, "acked": 0, "state": "running"}}}, [])
    assert run(lambda: system_health.tell(found)) == 1  # "told": to the worker's log, and not again while it lasts
    assert outbox_events("system.warning") == []
    assert run(lambda: system_health.tell(found)) == 0
