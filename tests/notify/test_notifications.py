"""Phase 20: events, the outbox, in-app notifications and the audit log (PRD AC19, FR-MQ6, FR-N1, N2, N4).

  AC19    sharing a link makes exactly one in-app notice and one email for the Viewer, and one audit row, even
          when the same event is delivered twice ("Check: publish the same event twice")
  FR-MQ6  an event is saved in the outbox in the same transaction as its change; the relay sends it
  FR-N1   the Notifications page: newest first, unread count, "Mark all as read"
  FR-N2   in-app and/or email for each kind; sign-in codes and resets are always on (422)
  FR-N4   a listener is a queue and a binding; whoever publishes doesn't know who listens

No relay or worker runs in the tests: the API's events wait in the outbox table. Each test that needs RabbitMQ
sends them on to the test vhost (snip_test) with the real relay and runs the real consumers, one message at a
time. The others hand an event straight to a consumer's work (handle_once), which is what the consumer does.

The world (on top of tests/helpers.py: 1 Riya admin, 2 Meera coordinator, 3 Dev member, 5 Ina invited):
6 Vik, a viewer in no workspace. Meera's workspace "Diwali" has Dev as a member.
"""

import asyncio
import json
from datetime import datetime, timezone

import pytest

import config
import database.db as db
import helpers
from database.tenant import SYSTEM, use_context
from helpers import api, as_app, as_user, one, sql
from services import rate_limit
from services.admin import audit
from services.links import alerts
from services.messaging import outbox, rabbit
from services.notify import mailer, notifications
from services.messaging.events import new_event
from services.messaging.processed_events import handle_once
from test_emails import FakeMailServer, handle_next

RIYA, MEERA, DEV, OLGA, INA, VIK = range(1, 7)
WS = 1


@pytest.fixture(autouse=True)
def world():
    sql("INSERT INTO users(company_id, role_id, full_name, email, is_active) VALUES (1, 4, 'Vik Rao', 'vik@sniptest.in', true)")
    made = api().post("/workspaces", headers=as_user(MEERA), json={"name": "Diwali", "members": [{"user_id": DEV, "role": "member"}]})
    assert made.status_code == 201, made.text


async def _purge_everything() -> None:
    channel = await (await rabbit.connection()).channel()
    names = [n for q in rabbit.QUEUES for n in (q.name, q.dlq, *q.retry_queues)] + [w.name for w in rabbit.WAIT_QUEUES]
    for name in names:
        await (await channel.get_queue(name, ensure=False)).purge()
    await channel.close()


@pytest.fixture
def broker():
    """The test vhost's queues, declared and empty before and after the test."""
    async def clean():
        try:
            await rabbit.declare_topology()
            await _purge_everything()
        finally:
            await rabbit.close_rabbit()

    asyncio.run(clean())
    yield
    asyncio.run(clean())


# ---------- small tools ----------


def link(alias: str | None = None, title: str | None = None) -> dict:
    body = {"workspace_id": WS, "destination": "https://acme.in/sale", **({"alias": alias} if alias else {}),
            **({"title": title} if title else {})}
    response = api().post("/links", headers=as_user(DEV), json=body)
    assert response.status_code == 201, response.text
    return response.json()


def share(user: int, link_id: int, **body):
    return api().post(f"/links/{link_id}/shares", headers=as_user(MEERA), json={"user_id": user, **body})


def run(steps):
    """Runs async steps that use RabbitMQ in one event loop, and closes the connection after."""
    async def go():
        try:
            return await steps()
        finally:
            await rabbit.close_rabbit()

    return asyncio.run(go())


def relay() -> int:
    """The worker's relay, once: sends what's waiting in the outbox to the test vhost."""
    return run(outbox.relay_once)


async def handle_all(queue: rabbit.WorkQueue, consumer: str, work) -> list[str]:
    """What the consumer does with every message now in `queue`: handle()'s outcome for each, in order."""
    channel = await (await rabbit.connection()).channel(publisher_confirms=True)
    try:
        outcomes = []
        source = await channel.get_queue(queue.name, ensure=False)
        while (message := await source.get(no_ack=False, fail=False)) is not None:
            outcomes.append(await rabbit.handle(channel, queue, consumer, work, message))
        return outcomes
    finally:
        await channel.close()


def run_listeners() -> dict[str, list[str]]:
    """The notification and audit workers, over everything that reached their queues."""
    async def steps():
        return {"notify": await handle_all(notifications.QUEUE, notifications.CONSUMER, notifications.deliver),
                "audit": await handle_all(audit.QUEUE, audit.CONSUMER, audit.write)}

    return run(steps)


def tell(event) -> bool:
    """The notification worker's work for one event, exactly as it does it (once per event)."""
    return asyncio.run(handle_once(notifications.CONSUMER, event, notifications.deliver))


def notices(user_id: int | None = None) -> list[tuple]:
    """(user_id, type, title) of every notice, oldest first."""
    return [tuple(r) for r in sql("SELECT user_id, type, title FROM notifications WHERE CAST(:u AS int) IS NULL OR user_id = :u "
                                  "ORDER BY id", u=user_id)]


def notice_emails() -> list:
    """The notification emails queued so far (helpers.OUTBOX holds every email the app queued)."""
    return [event for event, _ in helpers.OUTBOX if event.payload["template"] == "notice"]


# ---------- AC19: one share, one notice, one email, one audit row, however often it's delivered ----------


def test_ac19_publishing_the_same_share_event_twice_makes_one_notice_one_email_and_one_audit_row(broker):
    made = link("diwali", title="Diwali sale")
    assert share(VIK, made["id"], days=7).status_code == 200
    [event] = helpers.outbox_events("link.shared")

    assert relay() >= 1  # link.created, link.shared and the share's reminder
    # The relay dies after publishing but before marking the row sent: next time it publishes it again.
    sql("UPDATE outbox SET published_at = NULL WHERE event_id = :e", e=event.event_id)
    assert relay() == 1  # the very same event, the same event_id, a second time
    outcomes = run_listeners()

    assert outcomes["notify"] == ["done", "duplicate"]  # notify.inapp got link.shared twice
    assert sorted(outcomes["audit"]) == ["done", "done", "duplicate"]  # audit.write: link.created + link.shared twice
    assert notices() == [(VIK, "link.shared", "Meera Shah shared a link with you")]
    assert one("SELECT count(*) FROM notifications WHERE event_id = :e", e=event.event_id) == 1
    assert one("SELECT count(*) FROM audit_log WHERE event_id = :e", e=event.event_id) == 1
    [email] = notice_emails()
    assert (email.payload["user_id"], email.payload["to"]) == (VIK, "vik@sniptest.in")
    assert mailer.unseal(email.payload["sealed"])["title"] == "Meera Shah shared a link with you"


def test_ac19_even_a_crash_after_the_email_was_queued_sends_one_email(broker, monkeypatch):
    """The notification worker queues the email, then dies before its commit: RabbitMQ delivers the event again
    and the work runs again. The email's event_id comes from the event, so it's the same email both times, and
    the email worker sends one event_id once."""
    made = link()
    share(VIK, made["id"], days=7)
    [event] = helpers.outbox_events("link.shared")

    async def deliver_without_marking_it_done():
        async with db.SessionLocal() as session:
            await use_context(session, event.company_id, None, SYSTEM)
            await notifications.deliver(session, event)
            await session.commit()

    asyncio.run(deliver_without_marking_it_done())
    asyncio.run(deliver_without_marking_it_done())  # the second run of the same work
    first, second = notice_emails()
    assert first.event_id == second.event_id  # the same email, twice
    assert len(notices(VIK)) == 1  # UNIQUE (user_id, event_id): still one notice

    async def send_them():
        mail = await FakeMailServer().start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        try:
            for queued, priority in helpers.OUTBOX:
                await rabbit.publish(queued, exchange=rabbit.DEFAULT, routing_key=mailer.EMAIL_QUEUE.name, priority=priority)
            helpers.OUTBOX.clear()
            return [await handle_next(), await handle_next(), await handle_next()], mail.received
        finally:
            await mail.stop()

    outcomes, received = run(send_them)
    assert outcomes == ["done", "duplicate", None]
    assert received == [("vik@sniptest.in", "Meera Shah shared a link with you")]


# ---------- FR-MQ6: the outbox ----------


def test_an_event_is_saved_with_its_change_or_not_at_all(monkeypatch):
    made = link()
    assert share(DEV, made["id"], days=7).status_code == 422  # Dev isn't a Viewer: refused, nothing saved
    assert helpers.outbox_events("link.shared") == []

    from routes.links import link_sharing

    async def broken(*args, **kwargs):
        raise RuntimeError("the database went away")

    monkeypatch.setattr(link_sharing.delayed, "remind_share_ending", broken)  # fails after the event was added
    assert share(VIK, made["id"], days=7).status_code == 500
    assert helpers.outbox_events("link.shared") == [] and one("SELECT count(*) FROM link_shares") == 0  # neither

    monkeypatch.undo()
    assert share(VIK, made["id"], days=7).status_code == 200
    [event] = helpers.outbox_events("link.shared")
    share_id = one("SELECT id FROM link_shares")
    assert event.company_id == 1 and event.payload["share_id"] == share_id  # both
    assert {k: event.payload[k] for k in ("actor_id", "target", "viewer_id", "viewer_name", "again")} == \
        {"actor_id": MEERA, "target": f"link:{made['id']}", "viewer_id": VIK, "viewer_name": "Vik Rao", "again": False}


def test_the_relay_sends_each_event_once_and_health_shows_what_waits(broker):
    made = link()
    api().delete(f"/links/{made['id']}", headers=as_user(DEV))
    waiting = one("SELECT count(*) FROM outbox WHERE published_at IS NULL")
    assert waiting == 3  # link.created, link.deleted, trash.erase
    assert api().get("/health").json()["outbox_waiting"] == 3
    assert relay() == 3
    assert relay() == 0  # sent ones are marked: never sent again
    assert api().get("/health").json()["outbox_waiting"] == 0
    assert one("SELECT count(*) FROM outbox WHERE published_at IS NULL") == 0


def test_clean_up_forgets_sent_events_after_a_week_but_never_unsent_ones():
    made = link()
    sql("UPDATE outbox SET created_at = now() - interval '30 days'")  # old, and never sent
    sql("INSERT INTO outbox(company_id, event_id, type, exchange, routing_key, created_at, published_at) VALUES "
        "(1, '01JFQ3Z8K2V7X9ABCDEFGHJKM1', 'link.created', 'snip.events', 'link.created', now(), now() - interval '8 days'), "
        "(1, '01JFQ3Z8K2V7X9ABCDEFGHJKM2', 'link.created', 'snip.events', 'link.created', now(), now() - interval '6 days')")
    from services.cleanup import remove_expired

    assert asyncio.run(remove_expired())["outbox"] == 1
    assert sorted(r[0] for r in sql("SELECT event_id FROM outbox")) == sorted(
        [helpers.outbox_events("link.created")[0].event_id, "01JFQ3Z8K2V7X9ABCDEFGHJKM2"])
    assert made  # its unsent row stayed


def test_row_level_security_anyone_may_add_to_the_outbox_but_only_the_relay_reads_it():
    link()
    assert as_app("SELECT count(*) FROM outbox", company=1, user=DEV, role="member")[0][0] == 0  # the API can't read it
    assert as_app("SELECT count(*) FROM outbox", company=1, role=SYSTEM)[0][0] == 1  # the relay can
    assert as_app("SELECT count(*) FROM outbox", company=2, role=SYSTEM)[0][0] == 0  # one company at a time
    assert as_app("SELECT snip_outbox_companies()") == [(1,)]  # which companies have events waiting: no rows


# ---------- who is told about what ----------


def test_a_coordinator_changing_dev_s_link_tells_dev_but_dev_changing_it_tells_nobody():
    made = link(title="Diwali sale")
    assert api().patch(f"/links/{made['id']}", headers=as_user(DEV), json={"title": "Diwali sale 2"}).status_code == 200
    assert api().patch(f"/links/{made['id']}", headers=as_user(MEERA), json={"destination": "https://acme.in/new"}).status_code == 200
    for event in helpers.outbox_events("link.updated"):
        tell(event)
    assert notices() == [(DEV, "link.updated", f"Meera Shah changed your link Diwali sale 2 (/{made['code']})")]
    assert one("SELECT body FROM notifications") == "Changed: destination."
    assert one("SELECT link FROM notifications") == f"/links/{made['id']}"


def test_moving_someone_s_link_to_trash_tells_the_owner():
    made = link()
    assert api().delete(f"/links/{made['id']}", headers=as_user(MEERA)).status_code == 200
    [event] = helpers.outbox_events("link.deleted")
    tell(event)
    assert notices() == [(DEV, "link.deleted", f"Meera Shah moved your link /{made['code']} to Trash")]


def test_a_change_of_owner_tells_the_old_owner():
    made = link()
    assert api().post(f"/links/{made['id']}/owner", headers=as_user(MEERA), json={"user_id": MEERA}).status_code == 200
    [event] = helpers.outbox_events("link.updated")
    assert (event.payload["owner_id"], event.payload["previous_owner_id"]) == (MEERA, DEV)
    tell(event)
    assert notices() == [(DEV, "link.updated", f"Meera Shah gave your link /{made['code']} to Meera Shah")]  # not the actor


def test_disabling_someone_tells_the_company_s_coordinators():
    assert api().post(f"/users/{DEV}/disable", headers=as_user(RIYA), json={"reason": "Left the company"}).status_code == 200
    [event] = helpers.outbox_events("user.disabled")
    assert {k: event.payload[k] for k in ("actor_id", "target", "user_name", "reason")} == \
        {"actor_id": RIYA, "target": f"user:{DEV}", "user_name": "Dev Mehta", "reason": "Left the company"}
    tell(event)
    assert notices() == [(MEERA, "user.disabled", "Dev Mehta was disabled")]
    assert one("SELECT link FROM notifications") == "/links?view=owner_disabled"


def test_a_link_over_its_click_limit_tells_the_owner_and_the_coordinators_once_an_hour():
    made = link()
    asyncio.run(alerts.link_over_limit(made["id"], 1, rate_limit.REDIRECT_CODE))
    asyncio.run(alerts.link_over_limit(made["id"], 1, rate_limit.REDIRECT_CODE))  # the same minute: nothing new
    sql("UPDATE link_alerts SET window_start = window_start - interval '10 minutes'")
    asyncio.run(alerts.link_over_limit(made["id"], 1, rate_limit.REDIRECT_CODE))  # ten minutes later: an alert, no event
    [event] = helpers.outbox_events("link.spike")
    assert one("SELECT count(*) FROM link_alerts") == 2
    tell(event)
    assert sorted(n[0] for n in notices()) == [MEERA, DEV]
    assert sorted(e.payload["user_id"] for e in notice_emails()) == [MEERA, DEV]  # by email too, by default

    sql("UPDATE link_alerts SET window_start = window_start - interval '2 hours'")
    asyncio.run(alerts.link_over_limit(made["id"], 1, rate_limit.REDIRECT_CODE))  # quiet for an hour: tell them again
    assert len(helpers.outbox_events("link.spike")) == 2


def test_reminders_tell_the_viewer_and_the_sharer_and_the_admin_who_invited():
    made = link()
    share(VIK, made["id"], days=7)
    [(reminder, _, _)] = helpers.later("share.expiring")
    tell(reminder)
    assert sorted(n[:2] for n in notices()) == [(MEERA, "share.expiring"), (VIK, "share.expiring")]

    invited = api().post("/invites", headers=as_user(RIYA), json={"email": "kiran@sniptest.in", "full_name": "Kiran Iyer",
                                                                   "role": "member", "expires_hours": 24})
    assert invited.status_code == 201
    [(reminder, _, _)] = helpers.later("invite.expiring")
    tell(reminder)
    assert notices(RIYA) == [(RIYA, "invite.expiring", "Kiran Iyer's invite expires in 6 hours")]


def test_people_who_cant_sign_in_are_not_told():
    made = link()
    share(VIK, made["id"], days=7)
    sql("UPDATE users SET is_active = false, disabled_at = now() WHERE id = :v", v=VIK)
    [event] = helpers.outbox_events("link.shared")
    assert tell(event) is True  # handled ...
    assert notices() == [] and notice_emails() == []  # ... and nobody to tell


def test_handling_an_event_twice_does_the_work_once():
    made = link()
    share(VIK, made["id"], days=7)
    [event] = helpers.outbox_events("link.shared")
    assert tell(event) is True
    assert tell(event) is False  # processed_events: a duplicate
    assert len(notices()) == 1 and len(notice_emails()) == 1


# ---------- FR-N4: a new listener is a queue and a binding ----------


def test_a_new_listener_needs_only_a_queue_and_a_binding(broker):
    made = link()
    share(VIK, made["id"], days=7)

    async def steps():
        channel = await (await rabbit.connection()).channel()
        newcomer = await channel.declare_queue("", exclusive=True)  # a listener nobody told the API about
        await newcomer.bind(rabbit.EVENTS, routing_key="link.*")
        await outbox.relay_once()
        await asyncio.sleep(0.1)
        got = []
        while (message := await newcomer.get(no_ack=True, fail=False)) is not None:
            got.append(json.loads(message.body)["type"])
        await channel.close()
        return got

    assert run(steps) == ["link.created", "link.shared"]  # every link event, with no change to the publisher
    assert run_listeners()["notify"] == ["done"]  # and the notification worker still got its copy


# ---------- FR-N1: the Notifications page ----------


def test_the_feed_is_newest_first_with_an_unread_count_and_mark_all_as_read():
    for title in ("First", "Second", "Third"):
        made = link(title=title)
        share(VIK, made["id"], days=7)
    for event in helpers.outbox_events("link.shared"):
        tell(event)

    feed = api().get("/notifications", headers=as_user(VIK)).json()
    assert [n["title"] for n in feed["notifications"]] == ["Meera Shah shared a link with you"] * 3
    assert [n["body"].split(" (/")[0] for n in feed["notifications"]] == ["Third", "Second", "First"]  # newest first
    assert feed["unread"] == 3 and feed["next_before"] is None

    page = api().get("/notifications?limit=2", headers=as_user(VIK)).json()
    assert len(page["notifications"]) == 2 and page["next_before"] == page["notifications"][1]["id"]
    rest = api().get(f"/notifications?limit=2&before={page['next_before']}", headers=as_user(VIK)).json()
    assert [n["id"] for n in rest["notifications"]] == [feed["notifications"][2]["id"]] and rest["next_before"] is None

    newest = feed["notifications"][0]["id"]
    assert api().post(f"/notifications/{newest}/read", headers=as_user(VIK)).status_code == 204
    assert api().get("/notifications", headers=as_user(VIK)).json()["unread"] == 2
    assert api().post("/notifications/read-all", headers=as_user(VIK)).status_code == 204
    after = api().get("/notifications", headers=as_user(VIK)).json()
    assert after["unread"] == 0 and all(n["read"] for n in after["notifications"])


def test_nobody_reads_or_marks_someone_else_s_notices():
    made = link()
    share(VIK, made["id"], days=7)
    tell(helpers.outbox_events("link.shared")[0])
    vik_s = one("SELECT id FROM notifications")
    assert api().get("/notifications", headers=as_user(MEERA)).json() == {"notifications": [], "unread": 0, "next_before": None}
    assert api().post(f"/notifications/{vik_s}/read", headers=as_user(MEERA)).status_code == 404
    assert one("SELECT read_at FROM notifications") is None
    assert as_app("SELECT count(*) FROM notifications", company=1, user=MEERA, role="coordinator")[0][0] == 0
    assert as_app("UPDATE notifications SET read_at = now()", company=1, user=MEERA, role="coordinator") == 0
    with pytest.raises(Exception, match="row-level security"):  # only the worker adds notices
        as_app("INSERT INTO notifications(company_id, user_id, event_id, type, title) VALUES (1, :v, 'x', 'link.shared', 'Fake')",
               company=1, user=MEERA, role="coordinator", v=VIK)


def test_the_page_needs_a_session():
    assert api().get("/notifications").status_code == 401


# ---------- FR-N2: in-app and/or email, per kind ----------


def test_each_person_sees_only_the_kinds_they_can_get_and_the_always_on_ones():
    viewer = api().get("/notifications/prefs", headers=as_user(VIK)).json()
    assert [(p["event_type"], p["in_app"], p["email"]) for p in viewer["prefs"]] == [
        ("link.shared", True, True), ("share.expiring", True, False),
        ("report.ready", True, True), ("report.failed", True, False)]  # Phase 21: reports they asked for
    assert [(p["event_type"], p["email"], p["locked"]) for p in viewer["always_on"]] == [
        ("sign_in_code", True, True), ("password_reset", True, True)]
    member = api().get("/notifications/prefs", headers=as_user(DEV)).json()
    assert [p["event_type"] for p in member["prefs"]] == ["share.expiring", "link.updated", "link.deleted", "link.spike",
                                                          "report.ready", "report.failed"]
    admin = api().get("/notifications/prefs", headers=as_user(RIYA)).json()
    assert [p["event_type"] for p in admin["prefs"]] == ["invite.expiring"]


@pytest.mark.parametrize("event_type, code", [("sign_in_code", "ALWAYS_ON"), ("password_reset", "ALWAYS_ON"),
                                              ("link.spike", "UNKNOWN_NOTIFICATION"), ("nonsense", "UNKNOWN_NOTIFICATION")])
def test_security_emails_cant_be_turned_off_and_unknown_kinds_are_refused(event_type, code):
    response = api().put("/notifications/prefs", headers=as_user(VIK), json={"event_type": event_type, "in_app": False, "email": False})
    assert (response.status_code, response.json()["error"]) == (422, code)
    assert one("SELECT count(*) FROM notification_prefs") == 0


def test_the_database_itself_refuses_a_choice_for_security_emails():
    with pytest.raises(Exception, match="notification_prefs_security_always_on"):
        sql("INSERT INTO notification_prefs(user_id, event_type, company_id, in_app, email) VALUES (:v, 'sign_in_code', 1, false, false)", v=VIK)


def test_a_viewer_who_wants_shares_in_the_app_only_gets_no_email_and_neither_gets_nothing():
    chosen = api().put("/notifications/prefs", headers=as_user(VIK), json={"event_type": "link.shared", "in_app": True, "email": False})
    assert chosen.status_code == 200
    assert chosen.json()["prefs"][0] | {"default": None} == {"event_type": "link.shared", "label": "A link is shared with me",
                                                             "in_app": True, "email": False, "locked": False, "default": None}
    first, second = link(), link()
    share(VIK, first["id"], days=7)
    tell(helpers.outbox_events("link.shared")[0])
    assert len(notices(VIK)) == 1 and notice_emails() == []  # in the app, no email

    api().put("/notifications/prefs", headers=as_user(VIK), json={"event_type": "link.shared", "in_app": False, "email": False})
    share(VIK, second["id"], days=7)
    tell(helpers.outbox_events("link.shared")[1])
    assert len(notices(VIK)) == 1 and notice_emails() == []  # nothing new at all

    back = api().put("/notifications/prefs", headers=as_user(VIK), json={"event_type": "link.shared", "in_app": True, "email": True})
    assert back.json()["prefs"][0]["email"] is True
    assert one("SELECT count(*) FROM notification_prefs") == 0  # the default again: no row needed


def test_choices_are_private():
    api().put("/notifications/prefs", headers=as_user(VIK), json={"event_type": "link.shared", "in_app": False, "email": False})
    assert as_app("SELECT count(*) FROM notification_prefs", company=1, user=MEERA, role="coordinator")[0][0] == 0
    assert as_app("UPDATE notification_prefs SET email = true", company=1, user=MEERA, role="coordinator") == 0
    assert as_app("SELECT count(*) FROM notification_prefs", company=1, role=SYSTEM)[0][0] == 1  # the worker reads them


# ---------- the audit log ----------


def test_the_audit_worker_writes_one_row_per_event_with_who_what_and_when():
    made = link()
    share(VIK, made["id"], days=7)
    event = helpers.outbox_events("link.shared")[0]
    assert asyncio.run(handle_once(audit.CONSUMER, event, audit.write)) is True
    assert asyncio.run(handle_once(audit.CONSUMER, event, audit.write)) is False
    row = sql("SELECT event, actor_id, target, at, details FROM audit_log")
    assert len(row) == 1
    name, actor, target, at, details = row[0]
    assert (name, actor, target, at) == ("link.shared", MEERA, f"link:{made['id']}", event.occurred_at)
    assert "actor_id" not in details and "target" not in details and details["viewer_name"] == "Vik Rao"


def test_nobody_can_change_or_delete_an_audit_row_not_even_the_worker():
    event = new_event("user.disabled", 1, {"actor_id": RIYA, "target": f"user:{DEV}"})
    asyncio.run(handle_once(audit.CONSUMER, event, audit.write))
    for statement in ("UPDATE audit_log SET event = 'nothing'", "DELETE FROM audit_log"):
        with pytest.raises(Exception, match="permission denied"):
            as_app(statement, company=1, role=SYSTEM)
    assert one("SELECT event FROM audit_log") == "user.disabled"


def test_admins_read_their_company_s_audit_log_and_nobody_else_does():
    made = link()
    api().delete(f"/links/{made['id']}", headers=as_user(DEV))
    api().post(f"/users/{DEV}/role", headers=as_user(RIYA), json={"role": "viewer"})
    for event in helpers.outbox_events():
        if not event.type.startswith("trash."):  # the erase job goes to snip.delay, not to the listeners
            asyncio.run(handle_once(audit.CONSUMER, event, audit.write))

    page = api().get("/admin/audit", headers=as_user(RIYA)).json()
    assert [e["event"] for e in page["entries"]] == ["user.role_changed", "link.deleted", "link.created"]
    assert page["entries"][0]["actor"] == "Riya Kapoor" and page["entries"][0]["details"]["role"] == ["member", "viewer"]
    assert page["total"] == 3 and page["events"] == ["link.created", "link.deleted", "user.role_changed"]
    only_users = api().get("/admin/audit?event=user.", headers=as_user(RIYA)).json()
    assert [e["event"] for e in only_users["entries"]] == ["user.role_changed"]
    assert api().get("/admin/audit", headers=as_user(MEERA)).status_code == 403
    assert api().get("/admin/audit", headers=as_user(OLGA)).json()["entries"] == []  # another company's admin
    assert as_app("SELECT count(*) FROM audit_log", company=1, user=MEERA, role="coordinator")[0][0] == 0


# ---------- what each action publishes, and that no secret ever travels in an event ----------


def test_invites_resets_and_admin_actions_publish_events_without_any_secret():
    invited = api().post("/invites", headers=as_user(RIYA), json={"email": "kiran@sniptest.in", "full_name": "Kiran Iyer",
                                                                   "role": "member", "expires_hours": 24})
    kiran = invited.json()["user"]["id"]
    assert api().post("/auth/forgot-password", json={"email": "dev@sniptest.in"}).status_code == 200
    assert api().post("/auth/forgot-password", json={"email": "nobody@sniptest.in"}).status_code == 200  # no account: no event
    sql("UPDATE magic_links SET created_at = now() - interval '10 minutes'")  # past the resend cooldown
    assert api().post(f"/users/{MEERA}/reset-link", headers=as_user(RIYA)).status_code == 200
    assert api().post(f"/users/{kiran}/revoke", headers=as_user(RIYA)).status_code == 200
    assert api().post(f"/users/{DEV}/disable", headers=as_user(RIYA), json={}).status_code == 200
    assert api().post(f"/users/{DEV}/enable", headers=as_user(RIYA)).status_code == 200

    events = helpers.outbox_events()
    summary = [(e.type, e.payload.get("actor_id"), e.payload.get("target"), e.payload.get("how"))
               for e in events if not e.type.endswith(".expiring")]
    assert summary == [
        ("user.invited", RIYA, f"user:{kiran}", "invite"),
        ("password.reset_requested", None, f"user:{DEV}", "forgot_password"),  # nobody signed in did it
        ("password.reset_requested", RIYA, f"user:{MEERA}", "admin_link"),
        ("user.invite_revoked", RIYA, f"user:{kiran}", None),
        ("user.disabled", RIYA, f"user:{DEV}", None),
        ("user.enabled", RIYA, f"user:{DEV}", None),
    ]
    # The secrets went out in emails only, encrypted: not one of them, nor its token, is in any event.
    secret_values = [value for event, _ in helpers.OUTBOX
                     for key, value in mailer.unseal(event.payload["sealed"]).items() if key in ("link", "code")]
    assert len(secret_values) == 3  # the invite link, the reset code, the admin's reset link
    tokens = [value.split("token=")[1] if "token=" in value else value for value in secret_values]
    everything = json.dumps([e.payload for e in events])
    assert not any(secret in everything for secret in secret_values + tokens)


def test_every_link_change_publishes_its_event():
    made = link()
    api().patch(f"/links/{made['id']}", headers=as_user(DEV), json={"title": "New"})
    share(VIK, made["id"], days=7)
    api().delete(f"/links/{made['id']}/shares/{VIK}", headers=as_user(MEERA))
    api().delete(f"/links/{made['id']}", headers=as_user(DEV))
    api().post(f"/links/{made['id']}/restore", headers=as_user(DEV))
    link_events = [(e.type, e.payload["action"]) for e in helpers.outbox_events() if e.type.startswith("link.")]
    assert link_events == [("link.created", "created"), ("link.updated", "edited"), ("link.shared", "shared"),
                           ("link.unshared", "unshared"), ("link.deleted", "trashed"), ("link.restored", "restored")]
    assert one("SELECT count(*) FROM link_events") == 6  # the link's own history, as before
    assert all(e.occurred_at <= datetime.now(timezone.utc) for e in helpers.outbox_events())
