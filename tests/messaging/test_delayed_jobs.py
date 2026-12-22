"""Phase 19: delayed jobs on RabbitMQ (PRD FR-DJ1–DJ3, AC22).

  AC22    a link moved to Trash is erased by the delayed message after its time; a link restored before then
          is not. "Short TTL in test config": the tests' wait is TRASH_ERASE_SECONDS = 2 (conftest.py), not 30 days
  FR-DJ2  sharing a link until a date sends share.expiring for one day before that date
  FR-DJ3  sending an invite sends invite.expiring for 6 hours before it ends

The API saves its delayed jobs in the outbox table (Phase 20); no relay runs in the tests, so they stay there and
helpers.later() reads them. The tests that need RabbitMQ's real waiting send them on to the test vhost (snip_test).

The world (on top of tests/helpers.py: 1 Riya admin, 2 Meera coordinator, 3 Dev member, 5 Ina invited):
6 Vik, a viewer in no workspace. Meera's workspace "Diwali" has Dev as a member.
"""

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest

import config
import helpers
from helpers import api, as_user, one, sql
from services.messaging import delayed, outbox, rabbit
from services.messaging.events import new_event
from services.messaging.processed_events import handle_once

RIYA, MEERA, DEV, OLGA, INA, VIK = range(1, 7)
WS = 1
LATER_QUEUES = ["later.due", "later.due.dlq", *(w.name for w in rabbit.WAIT_QUEUES if w.target == "later.due")]
ALL_QUEUES = ["trash.erase", "trash.erase.wait", "trash.erase.dlq", "notify.inapp", "audit.write", *LATER_QUEUES]


@pytest.fixture(autouse=True)
def world():
    sql("INSERT INTO users(company_id, role_id, full_name, email, is_active) VALUES (1, 4, 'Vik Rao', 'vik@sniptest.in', true)")
    made = api().post("/workspaces", headers=as_user(MEERA), json={"name": "Diwali", "members": [{"user_id": DEV, "role": "member"}]})
    assert made.status_code == 201, made.text


@pytest.fixture
def broker():
    """The test vhost's queues, declared and empty before and after the test."""
    async def clean():
        try:
            await rabbit.declare_topology()
            channel = await (await rabbit.connection()).channel()
            for name in ALL_QUEUES:
                await (await channel.get_queue(name, ensure=False)).purge()
            await channel.close()
        finally:
            await rabbit.close_rabbit()

    asyncio.run(clean())
    yield
    asyncio.run(clean())


# ---------- small tools ----------


def link(alias: str | None = None) -> dict:
    body = {"workspace_id": WS, "destination": "https://acme.in/sale", **({"alias": alias} if alias else {})}
    response = api().post("/links", headers=as_user(DEV), json=body)
    assert response.status_code == 201, response.text
    return response.json()


def trash(link_id: int) -> None:
    assert api().delete(f"/links/{link_id}", headers=as_user(DEV)).status_code == 200


def restore(link_id: int) -> None:
    assert api().post(f"/links/{link_id}/restore", headers=as_user(DEV)).status_code == 200


def visit(code: str) -> int:
    return api().get(f"/{code}", follow_redirects=False).status_code


def exists(link_id: int) -> bool:
    return one("SELECT count(*) FROM links WHERE id = :id", id=link_id) == 1


def share(user: int, link_id: int, **body):
    return api().post(f"/links/{link_id}/shares", headers=as_user(MEERA), json={"user_id": user, **body})


async def depth(name: str) -> int:
    channel = await (await rabbit.connection()).channel()
    try:
        return (await channel.declare_queue(name, passive=True)).declaration_result.message_count
    finally:
        await channel.close()


async def send_for_real(items) -> None:
    """What the API would have sent to snip.delay, sent now to the test vhost."""
    for event, key, wait in items:
        await rabbit.publish(event, exchange=rabbit.DELAY, routing_key=key, delay=wait)


async def erase_next() -> str | None:
    """The worker's handling of the next trash.erase message: handle()'s outcome, or None if there's none."""
    channel = await (await rabbit.connection()).channel(publisher_confirms=True)
    try:
        message = await (await channel.get_queue("trash.erase", ensure=False)).get(no_ack=False, fail=False)
        if message is None:
            return None
        return await rabbit.handle(channel, delayed.TRASH_QUEUE, delayed.ERASE_CONSUMER, delayed.erase, message)
    finally:
        await channel.close()


async def step_one(event, headers: dict | None = None) -> str:
    """Puts one message in later.due and lets the worker's step() handle it."""
    await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key="later.due", headers=headers)
    channel = await (await rabbit.connection()).channel(publisher_confirms=True)
    try:
        for _ in range(50):
            message = await (await channel.get_queue("later.due", ensure=False)).get(no_ack=False, fail=False)
            if message is not None:
                return await delayed.step(channel, message)
            await asyncio.sleep(0.02)
        raise AssertionError("the message never reached later.due")
    finally:
        await channel.close()


def reminder(type_: str, payload: dict, due: datetime):
    return new_event(type_, 1, {**payload, "due_at": due.isoformat()})


# ---------- FR-DJ1, AC22: Trash ----------


def test_moving_a_link_to_trash_sends_one_erase_message_that_waits_the_trash_time():
    made = link("dev-ig")
    trash(made["id"])
    [(event, key, wait)] = helpers.later("trash.erase")
    assert key == "trash.erase" and wait == timedelta(seconds=config.TRASH_ERASE_SECONDS)
    assert event.company_id == 1 and event.payload["link_id"] == made["id"] and event.payload["code"] == "dev-ig"
    deleted_at = one("SELECT deleted_at FROM links WHERE id = :id", id=made["id"])
    assert datetime.fromisoformat(event.payload["deleted_at"]) == deleted_at  # what the worker will compare
    restore(made["id"])
    assert len(helpers.later("trash.erase")) == 1  # a restore sends nothing: the old message finds it restored


def test_ac22_the_delayed_message_erases_a_trashed_link_but_not_a_restored_one(broker):
    gone, kept = link("old-sale"), link("new-sale")
    trash(gone["id"])
    trash(kept["id"])
    restore(kept["id"])  # restored before its time is up
    jobs = helpers.later("trash.erase")  # what the relay would send

    async def run():
        try:
            started = time.monotonic()
            await send_for_real(jobs)
            assert (await depth("trash.erase.wait"), await depth("trash.erase")) == (2, 0)  # waiting in RabbitMQ
            while await depth("trash.erase") < 2:  # the wait (2 s) is over → RabbitMQ hands them on
                assert time.monotonic() - started < 10, "the messages never left trash.erase.wait"
                await asyncio.sleep(0.1)
            waited = time.monotonic() - started
            return waited, [await erase_next(), await erase_next(), await erase_next()]
        finally:
            await rabbit.close_rabbit()

    waited, outcomes = asyncio.run(run())
    assert waited >= config.TRASH_ERASE_SECONDS - 0.2  # not before its time
    assert outcomes == ["done", "done", None]  # both handled; the restored one's work was "do nothing"
    assert not exists(gone["id"]) and exists(kept["id"])
    assert one("SELECT count(*) FROM link_events WHERE link_id = :id", id=gone["id"]) == 0  # its history went with it
    assert visit("old-sale") == 404  # erased: gone, and the redirect's cache forgot it
    assert visit("new-sale") == 302  # restored: still redirects (AC11)


def test_trashed_restored_and_trashed_again_only_the_newest_message_erases_it():
    made = link()
    trash(made["id"])
    restore(made["id"])
    trash(made["id"])
    first, second = (event for event, _, _ in helpers.later("trash.erase"))
    time.sleep(config.TRASH_ERASE_SECONDS)  # both waits are over
    assert asyncio.run(handle_once(delayed.ERASE_CONSUMER, first, delayed.erase)) is True
    assert exists(made["id"])  # the first was for the earlier stay in Trash: it does nothing
    assert asyncio.run(handle_once(delayed.ERASE_CONSUMER, second, delayed.erase)) is True
    assert not exists(made["id"])


def test_the_same_erase_message_twice_does_the_work_once():
    made = link()
    trash(made["id"])
    [(event, _, _)] = helpers.later("trash.erase")
    time.sleep(config.TRASH_ERASE_SECONDS)
    assert asyncio.run(handle_once(delayed.ERASE_CONSUMER, event, delayed.erase)) is True
    assert asyncio.run(handle_once(delayed.ERASE_CONSUMER, event, delayed.erase)) is False  # processed_events
    assert not exists(made["id"])


def test_an_erase_message_that_arrives_before_its_time_erases_nothing(monkeypatch):
    made = link()
    trash(made["id"])
    [(event, _, _)] = helpers.later("trash.erase")
    monkeypatch.setattr(config, "TRASH_ERASE_SECONDS", 3600)  # it should have waited an hour
    asyncio.run(handle_once(delayed.ERASE_CONSUMER, event, delayed.erase))
    assert exists(made["id"])


def test_rabbitmq_down_the_erase_message_waits_in_the_outbox_and_goes_out_when_its_back(broker, monkeypatch):
    made = link()
    real_publish = rabbit.publish

    async def down(*args, **kwargs):
        raise ConnectionError("RabbitMQ is down")

    monkeypatch.setattr(rabbit, "publish", down)
    trash(made["id"])  # 200: the request never talks to RabbitMQ, it only saves the job in the outbox
    with pytest.raises(ConnectionError):
        asyncio.run(outbox.relay_once())  # the relay tries, fails ...
    assert [e.type for e in helpers.outbox_events("trash.erase", unsent_only=True)] == ["trash.erase"]  # ... nothing lost

    monkeypatch.setattr(rabbit, "publish", real_publish)  # RabbitMQ is back

    async def run():
        try:
            sent = await outbox.relay_once()
            return sent, await depth("trash.erase.wait")
        finally:
            await rabbit.close_rabbit()

    sent, waiting = asyncio.run(run())
    assert sent >= 1 and waiting == 1  # the erase message now waits its 30 days in RabbitMQ
    assert helpers.outbox_events(unsent_only=True) == []


# ---------- the reminder ladder ----------


@pytest.mark.parametrize("left, step", [
    (3 * 86400, 86400), (86400, 86400), (86399, 3600), (3600, 3600), (3000, 600), (600, 600),
    (90, 60), (59.9, 10), (10, 10), (9.9, 1), (0.2, 1),
])
def test_a_reminder_waits_on_the_longest_step_that_doesnt_go_past_its_time(left, step):
    assert delayed.step_for(left) == step
    assert delayed.step_key(left) == f"later.{rabbit._label(step)}"


def test_every_ladder_step_waits_a_fixed_time_and_hands_on_to_later_due():
    steps = {w.name: w for w in rabbit.WAIT_QUEUES if w.target == "later.due"}
    assert sorted(w.ttl_seconds for w in steps.values()) == sorted(rabbit.LATER_STEPS)
    assert all(w.routing_keys == (f"later.{w.name.rsplit('.', 1)[1]}",) for w in steps.values())
    [trash_wait] = [w for w in rabbit.WAIT_QUEUES if w.name == "trash.erase.wait"]
    assert trash_wait.ttl_seconds is None  # each Trash message carries its own (equal) wait


def test_a_reminder_hops_the_ladder_and_goes_out_when_due_not_before(broker):
    """End to end on the real broker: due in 2.5 s → 1 s, 1 s, then the last bit → snip.events → notify.inapp."""
    shared = share(VIK, link()["id"], days=7).json()["shares"][0]
    share_id = one("SELECT id FROM link_shares")
    ends = datetime.fromisoformat(shared["expires_at"])

    async def run():
        stop = asyncio.Event()
        worker = asyncio.create_task(delayed.consume_later(stop))
        try:
            due = datetime.now(timezone.utc) + timedelta(seconds=2.5)
            event = reminder("share.expiring", {"share_id": share_id, "link_id": 1, "viewer_id": VIK, "shared_by": MEERA,
                                                "expires_at": ends.isoformat()}, due)
            await rabbit.publish(event, exchange=rabbit.DELAY, routing_key=delayed.step_key(2.5))
            while await depth("notify.inapp") == 0:
                assert datetime.now(timezone.utc) < due + timedelta(seconds=5), "the reminder never went out"
                await asyncio.sleep(0.05)
            return datetime.now(timezone.utc) - due
        finally:
            stop.set()
            await worker
            await rabbit.close_rabbit()

    late = asyncio.run(run())
    assert timedelta(0) <= late < timedelta(seconds=2)  # never early; at most about a step late


# ---------- what the worker does with one message from later.due ----------


def test_a_reminder_that_is_not_due_yet_goes_onto_the_next_step(broker):
    event = reminder("share.expiring", {"share_id": 1}, datetime.now(timezone.utc) + timedelta(hours=2, minutes=5))

    async def run():
        try:
            return await step_one(event), await depth("later.wait.1h")
        finally:
            await rabbit.close_rabbit()

    assert asyncio.run(run()) == ("waiting", 1)


def test_a_due_reminder_that_is_still_true_goes_out_and_one_no_longer_true_is_dropped(broker):
    made = link()
    shared = share(VIK, made["id"], days=7).json()["shares"][0]
    payload = {"share_id": one("SELECT id FROM link_shares"), "link_id": made["id"], "viewer_id": VIK,
               "shared_by": MEERA, "expires_at": datetime.fromisoformat(shared["expires_at"]).isoformat()}
    now = datetime.now(timezone.utc)

    async def run():
        try:
            sent = await step_one(reminder("share.expiring", payload, now))
            in_queue = await depth("notify.inapp")
            stale = await step_one(reminder("share.expiring", {**payload, "expires_at": (now + timedelta(days=9)).isoformat()}, now))
            return sent, in_queue, stale, await depth("notify.inapp")
        finally:
            await rabbit.close_rabbit()

    assert asyncio.run(run()) == ("sent", 1, "dropped", 1)


def test_a_broken_or_unknown_reminder_goes_to_the_dead_letter_queue(broker):
    async def run():
        try:
            broken = await step_one(new_event("share.expiring", 1, {"share_id": 1}))  # no due_at
            unknown = await step_one(reminder("link.vanishing", {}, datetime.now(timezone.utc)))
            return broken, unknown, await depth("later.due.dlq")
        finally:
            await rabbit.close_rabbit()

    assert asyncio.run(run()) == ("dead", "dead", 2)


def test_a_reminder_whose_check_fails_comes_back_in_a_minute_then_gives_up(broker, monkeypatch):
    async def postgres_down(event):
        raise ConnectionError("Postgres is down")

    monkeypatch.setattr(delayed, "still_wanted", postgres_down)
    event = reminder("share.expiring", {"share_id": 1}, datetime.now(timezone.utc))

    async def run():
        try:
            first = await step_one(event)
            waiting = await depth("later.wait.1m")
            last = await step_one(event, headers={"x-attempt": delayed.MAX_TRIES - 1})
            return first, waiting, last, await depth("later.due.dlq")
        finally:
            await rabbit.close_rabbit()

    assert asyncio.run(run()) == ("retry", 1, "dead", 1)


# ---------- FR-DJ2: share.expiring ----------


def test_sharing_a_link_sends_share_expiring_for_a_day_before_the_end():
    made = link()
    shared = share(VIK, made["id"], days=7).json()["shares"][0]
    [(event, key, wait)] = helpers.later("share.expiring")
    ends = datetime.fromisoformat(shared["expires_at"])
    assert datetime.fromisoformat(event.payload["due_at"]) == ends - timedelta(hours=config.SHARE_REMINDER_HOURS)
    share_id = one("SELECT id FROM link_shares")
    assert event.payload | {"due_at": None} == {"share_id": share_id, "link_id": made["id"], "viewer_id": VIK,
                                                "shared_by": MEERA, "expires_at": ends.isoformat(), "due_at": None,
                                                "target": f"share:{share_id}", "label": f"/{made['code']}",
                                                "viewer_name": "Vik Rao"}
    assert key == "later.1d" and wait is None  # the ladder's steps have their own fixed waits

    soon = datetime.now(timezone.utc) + timedelta(hours=12)
    assert share(VIK, made["id"], expires_at=soon.isoformat()).status_code == 200
    assert len(helpers.later("share.expiring")) == 1  # ends within a day: no reminder for it


def test_a_share_reminder_checks_the_share_is_still_the_same_when_it_arrives():
    made = link()
    share(VIK, made["id"], days=7)
    share(VIK, made["id"], days=3)  # shared again: a new end date
    old, new = (event for event, _, _ in helpers.later("share.expiring"))
    assert asyncio.run(delayed.still_wanted(old)) is False  # for the old end date
    assert asyncio.run(delayed.still_wanted(new)) is True
    trash(made["id"])
    assert asyncio.run(delayed.still_wanted(new)) is False  # a link in Trash can't be opened anyway
    restore(made["id"])
    assert asyncio.run(delayed.still_wanted(new)) is True
    assert api().delete(f"/links/{made['id']}/shares/{VIK}", headers=as_user(MEERA)).status_code == 200
    assert asyncio.run(delayed.still_wanted(new)) is False  # unshared


# ---------- FR-DJ3: invite.expiring ----------


def invite(email: str = "kiran@sniptest.in", hours: int = 24) -> int:
    response = api().post("/invites", headers=as_user(RIYA), json={"email": email, "full_name": "Kiran Iyer", "role": "member",
                                                                   "expires_hours": hours})
    assert response.status_code == 201, response.text
    return response.json()["user"]["id"]


def test_an_invite_sends_invite_expiring_for_6_hours_before_it_ends():
    person = invite(hours=24)
    [(event, key, wait)] = helpers.later("invite.expiring")
    invite_id, ends = sql("SELECT id, expires_at FROM magic_links WHERE user_id = :u AND purpose = 'invite'", u=person)[0]
    assert datetime.fromisoformat(event.payload["due_at"]) == ends - timedelta(hours=config.INVITE_REMINDER_HOURS)
    assert {k: event.payload[k] for k in ("invite_id", "user_id", "sent_by")} == {"invite_id": invite_id, "user_id": person, "sent_by": RIYA}
    assert key == "later.1h" and wait is None  # 18 hours away: the 1 d step would go past it
    assert asyncio.run(delayed.still_wanted(event)) is True


def test_an_invite_reminder_does_nothing_once_the_invite_is_resent_revoked_or_accepted():
    person = invite()
    sql("UPDATE magic_links SET created_at = now() - interval '10 minutes' WHERE user_id = :u", u=person)  # past the cooldown
    assert api().post(f"/users/{person}/resend", headers=as_user(RIYA)).status_code == 200
    old, new = (event for event, _, _ in helpers.later("invite.expiring"))
    assert asyncio.run(delayed.still_wanted(old)) is False  # the old link no longer works
    assert asyncio.run(delayed.still_wanted(new)) is True
    sql("UPDATE magic_links SET used_at = now() WHERE user_id = :u", u=person)  # accepted
    assert asyncio.run(delayed.still_wanted(new)) is False
    sql("UPDATE magic_links SET used_at = NULL, revoked_at = now() WHERE user_id = :u", u=person)  # revoked
    assert asyncio.run(delayed.still_wanted(new)) is False
