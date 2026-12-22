"""Phase 17: emails through RabbitMQ (PRD FR-EM1–EM6, FR-N3, AC20, AC21).

  AC20  the mail server down: an invite is tried at +10 s, +1 min, +10 min, then shows Failed and sits in
        email.send.dlq; with the mail server back, Retry delivers it exactly once
  AC21  with 500 digests queued, a sign-in code requested afterwards is sent first

Runs against the real RabbitMQ (vhost snip_test) and a small fake mail server in this file, which answers like a
real one or fails the way a test tells it to. The retry queues' waits (10 s, 1 min, 10 min) aren't sat through:
a test takes the message out of the retry queue at once, as if its time were up (test_messaging.py already
checks that a retry queue's time-to-live sends messages back).
"""

import asyncio
import json
import re
import socket
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from aio_pika import Message

import config
import helpers
from helpers import api, one, put_login_code, signed_in, sql
from services.messaging import rabbit
from services.notify import email_worker, mailer
from services.messaging.events import new_event

QUEUE = mailer.EMAIL_QUEUE
RIYA, DEV, OLGA = 1, 3, 4  # admin of company 1, a member of company 1, admin of company 2


def person(user_id: int = DEV, company_id: int = 1, email: str = "dev@sniptest.in", name: str = "Dev Mehta"):
    """Enough of a User for the mailer (it reads these attributes only)."""
    return SimpleNamespace(id=user_id, company_id=company_id, email=email, full_name=name,
                           company=SimpleNamespace(name="Snip Test Co"), role=SimpleNamespace(name="member"))


# ---------- a fake mail server ----------


class FakeMailServer:
    """Answers SMTP like a real server. mode: "ok", "421" (busy: refuses at the greeting), "550" (no such
    mailbox). Every accepted email's (recipient, subject) is kept in `received`, in order."""

    def __init__(self, mode: str = "ok"):
        self.mode = mode
        self.received: list[tuple[str, str]] = []
        self.server = None

    async def start(self) -> "FakeMailServer":
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def _client(self, reader, writer):
        def say(line: str):
            writer.write(line.encode() + b"\r\n")

        try:
            if self.mode == "421":
                say("421 4.3.2 Service not available, try again later")
                await writer.drain()
                return
            say("220 fake.test ESMTP")
            to = ""
            while line := (await reader.readline()).decode().strip():
                verb = line.split(" ")[0].upper()
                if verb in ("EHLO", "HELO"):
                    say("250-fake.test")
                    say("250 8BITMIME")
                elif verb == "MAIL":
                    say("250 2.1.0 Ok")
                elif verb == "RCPT":
                    to = line.split(":", 1)[1].strip(" <>")
                    say("550 5.1.1 No such mailbox here" if self.mode == "550" else "250 2.1.5 Ok")
                elif verb == "DATA":
                    say("354 End data with <CR><LF>.<CR><LF>")
                    await writer.drain()
                    data = b""
                    while not data.endswith(b"\r\n.\r\n"):
                        data += await reader.readline()
                    subject = re.search(rb"^Subject: (.*)$", data, re.M).group(1).decode().strip()
                    self.received.append((to, subject))
                    say("250 2.0.0 Ok: queued as FAKE")
                elif verb == "QUIT":
                    say("221 Bye")
                    await writer.drain()
                    return
                else:
                    say("250 Ok")
                await writer.drain()
        finally:
            writer.close()


def closed_port() -> int:
    """A port nothing listens on: the mail server is down."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------- RabbitMQ helpers ----------


async def purge_email_queues() -> None:
    channel = await (await rabbit.connection()).channel()
    try:
        for name in [QUEUE.name, QUEUE.dlq, *QUEUE.retry_queues]:
            await (await channel.get_queue(name, ensure=False)).purge()
    finally:
        await channel.close()


@pytest.fixture(autouse=True)
def clean_queues(monkeypatch):
    async def run():
        try:
            await rabbit.declare_topology()
            await purge_email_queues()
        finally:
            await rabbit.close_rabbit()

    asyncio.run(run())
    monkeypatch.setattr(config, "SMTP_HOST", "127.0.0.1")
    yield
    asyncio.run(run())


async def depth(name: str) -> int:
    channel = await (await rabbit.connection()).channel()
    try:
        return (await channel.declare_queue(name, passive=True)).declaration_result.message_count
    finally:
        await channel.close()


async def handle_next(from_queue: str = QUEUE.name) -> str | None:
    """The worker's handling of the next message in `from_queue` (the email queue, or a retry queue as if its
    wait were over). Returns handle()'s outcome, or None if the queue is empty."""
    channel = await (await rabbit.connection()).channel(publisher_confirms=True)
    try:
        message = await (await channel.get_queue(from_queue, ensure=False)).get(no_ack=False, fail=False)
        if message is None:
            return None
        return await rabbit.handle(channel, QUEUE, email_worker.CONSUMER, email_worker.send, message, email_worker.on_failure)
    finally:
        await channel.close()


async def queue_for_real(coro) -> None:
    """Runs a mailer call (send_otp_email(...) …) with the real publisher instead of the test outbox."""
    await coro
    for event, priority in helpers.OUTBOX:
        await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key=QUEUE.name, priority=priority)
    helpers.OUTBOX.clear()


LOG_QUERY = "SELECT id, template, recipient, status, attempts, last_response, next_try_at, sent_at, priority FROM email_log ORDER BY id"


def log_row() -> dict:
    """The newest email_log row, as the owner sees it."""
    rows = sql(LOG_QUERY)
    return dict(rows[-1]._mapping) if rows else {}


async def log_row_now() -> dict:
    """The same, from inside a running event loop."""
    rows = await helpers._run([(LOG_QUERY, {})])
    return dict(rows[-1]._mapping) if rows else {}


def in_rabbit(steps):
    async def run():
        try:
            return await steps()
        finally:
            await rabbit.close_rabbit()

    return asyncio.run(run())


# ---------- the API queues; the message carries no readable secret ----------


def test_asking_for_a_sign_in_code_queues_one_urgent_email_and_answers_at_once():
    response = api().post("/auth/code", json={"email": "dev@sniptest.in"})
    assert response.status_code == 200
    [(event, priority)] = helpers.OUTBOX
    assert (event.type, event.company_id, priority) == ("email.send", 1, 9)  # sign-in codes jump the line (FR-N3)
    assert event.payload["template"] == "otp" and event.payload["to"] == "dev@sniptest.in"
    assert one("SELECT count(*) FROM email_log") == 0  # nothing sent yet: the worker hasn't run


def test_the_code_and_links_are_sealed_inside_the_message():
    async def run():
        await mailer.send_otp_email(person(), "424242", purpose="signin")
        await mailer.send_reset_email(person(), "https://snip.test/reset?token=very-secret-token", sent_by="Riya")

    asyncio.run(run())
    (otp, _), (reset, _) = helpers.OUTBOX
    for event, secret in [(otp, b"424242"), (reset, b"very-secret-token")]:
        assert secret not in event.to_bytes()  # not readable in RabbitMQ's disk, UI or dead-letter queue
    assert mailer.unseal(otp.payload["sealed"])["code"] == "424242"  # only the worker opens it
    assert otp.payload["expires_at"] is not None


@pytest.mark.parametrize("template, priority", [("otp", 9), ("reset", 9), ("invite", 5), ("welcome", 5),
                                                ("password_changed", 5), ("digest", 1)])
def test_each_kind_of_email_has_its_priority(template, priority):
    assert mailer.KINDS[template].priority == priority


def test_if_rabbitmq_is_down_the_email_is_sent_directly_and_rabbitmq_is_skipped_for_a_while(monkeypatch):
    tries, direct = [], []

    async def down(event, priority):
        tries.append(event)
        raise ConnectionError("RabbitMQ is down")

    async def send_now(to, subject, html_body, text_body):
        direct.append((to, subject))

    monkeypatch.setattr(mailer, "_publish", down)
    monkeypatch.setattr(mailer, "send_email", send_now)

    async def two_codes():
        await mailer.send_otp_email(person(), "111111")
        await mailer.send_otp_email(person(), "222222")

    asyncio.run(two_codes())
    assert direct == [("dev@sniptest.in", "111111 is your Snip sign-in code"), ("dev@sniptest.in", "222222 is your Snip sign-in code")]
    assert len(tries) == 1  # the second didn't wait for RabbitMQ again (RABBIT_RETRY_SECONDS)


# ---------- the worker ----------


def test_the_worker_sends_the_email_and_logs_it(monkeypatch):
    async def run():
        mail = await FakeMailServer().start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        try:
            await queue_for_real(mailer.send_otp_email(person(), "424242"))
            outcome = await handle_next()
            return outcome, mail.received
        finally:
            await mail.stop()

    outcome, received = in_rabbit(run)
    assert outcome == "done"
    assert received == [("dev@sniptest.in", "424242 is your Snip sign-in code")]
    row = log_row()
    assert (row["template"], row["recipient"], row["status"], row["attempts"], row["priority"]) == ("otp", "dev@sniptest.in", "sent", 1, 9)
    assert row["last_response"].startswith("250") and row["sent_at"] is not None
    assert "424242" not in json.dumps({k: str(v) for k, v in row.items()})  # the log never holds the code
    assert one("SELECT count(*) FROM processed_events WHERE consumer = 'email'") == 1


def test_ac20_mail_server_down_retries_at_10s_1m_10m_then_dead_letter_then_retry_delivers_once(monkeypatch):
    monkeypatch.setattr(config, "SMTP_PORT", closed_port())  # Mailpit stopped

    async def fail_four_times():
        await queue_for_real(mailer.send_invite_email(person(), "https://snip.test/invite?token=t0k3n", "Riya Kapoor", 48))
        seen = []
        for source in [QUEUE.name, *QUEUE.retry_queues]:  # attempt 1, then each retry queue "when its time is up"
            before = datetime.now(timezone.utc)
            seen.append((await handle_next(source), await log_row_now(), before))
        return seen, await depth(QUEUE.dlq)

    seen, dead = in_rabbit(fail_four_times)
    assert [outcome for outcome, _, _ in seen] == ["retry", "retry", "retry", "dead"]
    for (outcome, row, before), attempt, wait in zip(seen, [1, 2, 3, 4], [10, 60, 600, None]):
        assert row["attempts"] == attempt
        assert "connection refused" in row["last_response"]
        if wait is None:
            assert row["status"] == "failed" and row["next_try_at"] is None
        else:
            assert row["status"] == "retrying"
            assert timedelta(seconds=wait - 2) <= row["next_try_at"] - before <= timedelta(seconds=wait + 5)  # +10 s, +1 min, +10 min
    assert dead == 1  # sits in email.send.dlq

    admin = signed_in("riya@sniptest.in")
    listed = admin.get("/admin/emails?status=failed").json()
    [email] = listed["emails"]
    assert (email["template"], email["attempts"], email["max_attempts"], email["can_retry"]) == ("invite", 4, 4, True)
    assert "subject" not in email and listed["counts"]["failed"] == 1

    assert admin.post(f"/admin/emails/{email['id']}/retry").status_code == 202  # Mailpit is back; Retry
    assert (log_row()["status"], log_row()["attempts"]) == ("queued", 0)

    async def deliver():
        mail = await FakeMailServer().start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        try:
            assert await depth(QUEUE.dlq) == 0 and await depth(QUEUE.name) == 1  # moved out of the dead-letter queue
            outcome = await handle_next()
            return outcome, mail.received
        finally:
            await mail.stop()

    outcome, received = in_rabbit(deliver)
    assert outcome == "done"
    assert received == [("dev@sniptest.in", "Riya Kapoor invited you to Snip Test Co on Snip")]  # exactly once
    assert log_row()["status"] == "sent"
    again = admin.post(f"/admin/emails/{email['id']}/retry")
    assert (again.status_code, again.json()["error"]) == (409, "EMAIL_NOT_FAILED")


def test_a_message_delivered_twice_sends_one_email(monkeypatch):
    """FR-EM5: a retry republishes the same event_id; the worker sends it once."""
    async def run():
        mail = await FakeMailServer().start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        try:
            await mailer.send_welcome_email(person())
            [(event, priority)] = helpers.OUTBOX
            for _ in range(2):  # the same message, twice
                await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key=QUEUE.name, priority=priority)
            return [await handle_next(), await handle_next()], mail.received
        finally:
            await mail.stop()

    outcomes, received = in_rabbit(run)
    assert outcomes == ["done", "duplicate"] and len(received) == 1
    assert log_row()["attempts"] == 1


def test_a_550_goes_straight_to_the_dead_letter_queue_without_retries(monkeypatch):
    async def run():
        mail = await FakeMailServer("550").start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        try:
            await queue_for_real(mailer.send_welcome_email(person()))
            return await handle_next(), await depth(QUEUE.dlq), [await depth(q) for q in QUEUE.retry_queues]
        finally:
            await mail.stop()

    outcome, dead, retrying = in_rabbit(run)
    assert (outcome, dead, retrying) == ("dead", 1, [0, 0, 0])  # FR-EM3
    row = log_row()
    assert (row["status"], row["attempts"]) == ("failed", 1)
    assert row["last_response"].startswith("550 5.1.1")


def test_a_421_is_temporary_and_retried(monkeypatch):
    async def run():
        mail = await FakeMailServer("421").start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        try:
            await queue_for_real(mailer.send_welcome_email(person()))
            return await handle_next(), await depth(QUEUE.retry_queues[0])
        finally:
            await mail.stop()

    outcome, waiting = in_rabbit(run)
    assert (outcome, waiting) == ("retry", 1)
    assert log_row()["last_response"].startswith("421")


def test_a_retried_code_keeps_its_priority(monkeypatch):
    """FR-EM6: back from a retry queue, a sign-in code is still ahead of bulk mail."""
    monkeypatch.setattr(config, "SMTP_PORT", closed_port())

    async def run():
        await queue_for_real(mailer.send_otp_email(person(), "424242"))
        await handle_next()  # fails → email.send.retry.10s
        channel = await (await rabbit.connection()).channel()
        try:
            message = await (await channel.get_queue(QUEUE.retry_queues[0], ensure=False)).get(no_ack=True)
            return message.priority, message.headers["x-attempt"]
        finally:
            await channel.close()

    assert in_rabbit(run) == (9, 1)


def test_an_expired_code_is_not_sent_and_the_person_is_told_to_ask_for_a_new_one(monkeypatch):
    put_login_code(DEV, purpose="signin")

    async def run():
        mail = await FakeMailServer().start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        try:
            await mailer.send_otp_email(person(), "123456")
            [(event, priority)] = helpers.OUTBOX
            helpers.OUTBOX.clear()
            late = event.model_copy(update={"payload": {**event.payload, "expires_at": "2020-01-01T00:00:00+00:00"}})
            await rabbit.publish(late, exchange=rabbit.DEFAULT, routing_key=QUEUE.name, priority=priority)
            return await handle_next(), mail.received
        finally:
            await mail.stop()

    outcome, received = in_rabbit(run)
    assert (outcome, received) == ("dead", [])  # permanent: retrying can't un-expire it
    assert log_row()["status"] == "failed" and "expired" in log_row()["last_response"]

    tried = api().post("/auth/code/verify", json={"email": "dev@sniptest.in", "otp": "000000"})
    assert (tried.status_code, tried.json()["error"]) == (400, "CODE_NOT_DELIVERED")  # FR-EM6
    assert "new one" in tried.json()["message"]


def test_a_tampered_sealed_value_fails_for_good(monkeypatch):
    async def run():
        await mailer.send_welcome_email(person())
        [(event, priority)] = helpers.OUTBOX
        helpers.OUTBOX.clear()
        bad = event.model_copy(update={"payload": {**event.payload, "sealed": event.payload["sealed"][:-4] + "AAAA"}})
        await rabbit.publish(bad, exchange=rabbit.DEFAULT, routing_key=QUEUE.name, priority=priority)
        return await handle_next()

    assert in_rabbit(run) == "dead"
    assert "sealed" in log_row()["last_response"]


def test_other_events_on_the_email_queue_send_nothing():
    async def run():
        # a stray event put straight on the email queue (no business event is bound to it any more)
        await rabbit.publish(new_event("user.activated", 1, {"user_id": DEV}), exchange=rabbit.DEFAULT, routing_key=QUEUE.name)
        return await handle_next()

    assert in_rabbit(run) == "done"
    assert one("SELECT count(*) FROM email_log") == 0


# ---------- AC21: a code isn't stuck behind bulk mail ----------


def test_ac21_with_500_digests_queued_a_sign_in_code_requested_afterwards_is_sent_first(monkeypatch):
    async def run():
        mail = await FakeMailServer().start()
        monkeypatch.setattr(config, "SMTP_PORT", mail.port)
        stop = asyncio.Event()
        try:
            for i in range(500):
                await mailer.send_digest_email(person(), "this week", [("diwali", i)])
            await mailer.send_otp_email(person(), "424242")  # asked for afterwards
            for event, priority in helpers.OUTBOX:
                await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key=QUEUE.name, priority=priority)
            helpers.OUTBOX.clear()
            assert await depth(QUEUE.name) == 501

            worker = asyncio.create_task(email_worker.consume(stop))  # the real consumer, prefetch EMAIL_PREFETCH
            for _ in range(300):
                if len(mail.received) >= 5:
                    break
                await asyncio.sleep(0.05)
            stop.set()
            await worker
            return [subject for _, subject in mail.received]
        finally:
            await mail.stop()

    sent = in_rabbit(run)
    assert sent[0] == "424242 is your Snip sign-in code"  # first, ahead of 500 digests
    assert all(subject == "Your Snip links this week" for subject in sent[1:])


# ---------- the Email log API ----------


def test_only_admins_see_the_email_log_and_only_their_own_company():
    sql("INSERT INTO email_log(event_id, company_id, user_id, template, recipient, status, attempts) VALUES "
        "('01JFQ3Z8K2V7X9ABCDEFGHJKM1', 1, 3, 'otp', 'dev@sniptest.in', 'failed', 4), "
        "('01JFQ3Z8K2V7X9ABCDEFGHJKM2', 2, 4, 'otp', 'olga@otherco.in', 'failed', 4)")
    assert signed_in("dev@sniptest.in").get("/admin/emails").status_code == 403  # a member
    mine = signed_in("riya@sniptest.in").get("/admin/emails").json()
    assert [e["recipient"] for e in mine["emails"]] == ["dev@sniptest.in"]
    other_company = one("SELECT id FROM email_log WHERE company_id = 2")
    response = signed_in("riya@sniptest.in").post(f"/admin/emails/{other_company}/retry")
    assert (response.status_code, response.json()["error"]) == (404, "EMAIL_NOT_FOUND")


def test_retry_of_an_email_no_longer_in_the_dead_letter_queue_says_so():
    sql("INSERT INTO email_log(event_id, company_id, user_id, template, recipient, status, attempts) VALUES "
        "('01JFQ3Z8K2V7X9ABCDEFGHJKM1', 1, 3, 'invite', 'dev@sniptest.in', 'failed', 4)")
    admin = signed_in("riya@sniptest.in")
    response = admin.post("/admin/emails/1/retry")
    assert (response.status_code, response.json()["error"]) == (409, "EMAIL_NOT_IN_DLQ")
    assert admin.post("/admin/emails/retry-failed").json() == {"retried": 0, "missing": 1}


def test_retry_all_failed_moves_only_this_companys_failed_emails(monkeypatch):
    monkeypatch.setattr(config, "SMTP_PORT", closed_port())

    async def three_dead():
        for user in [person(), person(), person(user_id=OLGA, company_id=2, email="olga@otherco.in")]:
            await mailer.send_welcome_email(user)
        for event, priority in helpers.OUTBOX:  # straight into the dead-letter queue, as after 4 attempts
            await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key=QUEUE.name, priority=priority)
        helpers.OUTBOX.clear()
        channel = await (await rabbit.connection()).channel(publisher_confirms=True)
        try:
            for _ in range(3):
                message = await (await channel.get_queue(QUEUE.name, ensure=False)).get(no_ack=False)
                await rabbit.handle(channel, QUEUE, "email", email_worker.send, message, email_worker.on_failure)
        finally:
            await channel.close()

    monkeypatch.setattr(email_worker, "send", _always_permanent)
    in_rabbit(three_dead)
    assert one("SELECT count(*) FROM email_log WHERE status = 'failed'") == 3

    assert signed_in("riya@sniptest.in").post("/admin/emails/retry-failed").json() == {"retried": 2, "missing": 0}
    assert in_rabbit(lambda: depth(QUEUE.dlq)) == 1  # Olga's is still there: another company's
    assert [r[0] for r in sql("SELECT status FROM email_log ORDER BY id")] == ["queued", "queued", "failed"]


def test_retry_never_overwrites_what_the_worker_already_wrote(monkeypatch):
    # Found by the Module 4 mail drill (AC24): Retry moves the email back into email.send first, and resets its
    # row to "queued" after. When the worker was quicker (it took the email at once, sent it and wrote "sent" in
    # between), the reset overwrote that: a delivered email showed as queued, with 0 tries, for good.
    sql("INSERT INTO email_log(event_id, company_id, user_id, template, recipient, status, attempts) VALUES "
        "('01JFQ3Z8K2V7X9ABCDEFGHJKM2', 1, 3, 'invite', 'dev@sniptest.in', 'failed', 4)")

    async def moved_and_sent_at_once(queue, event_ids, limit=10_000):
        # what the worker does when it's quicker: sends the email and writes "sent" (its own connection)
        await asyncio.to_thread(sql, "UPDATE email_log SET status = 'sent', attempts = attempts + 1, "
                                     "last_response = '250 2.0.0 Ok', sent_at = now() WHERE event_id = :e",
                                e="01JFQ3Z8K2V7X9ABCDEFGHJKM2")
        return set(event_ids)

    monkeypatch.setattr(rabbit, "retry_dead", moved_and_sent_at_once)
    assert signed_in("riya@sniptest.in").post("/admin/emails/retry-failed").json() == {"retried": 1, "missing": 0}
    assert [tuple(r) for r in sql("SELECT status, attempts, last_response FROM email_log")] == [("sent", 5, "250 2.0.0 Ok")]


async def _always_permanent(db, event):
    raise rabbit.Permanent("550 5.1.1 No such mailbox here")
