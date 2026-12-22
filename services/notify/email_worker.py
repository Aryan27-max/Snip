"""The email worker: takes email.send messages, sends them over SMTP, logs every attempt (Phase 17; PRD FR-EM1–EM6).

    one message arrives (highest priority first: sign-in codes and resets before digests)
      → already sent? (processed_events)                       yes → ack, nothing more (FR-EM5: never twice)
      → expired code, unknown template, can't decrypt          → Permanent: straight to email.send.dlq
      → render the template, send over SMTP (10 s timeout)
          250                                                  → email_log "sent"; done
          4xx, timeout, connection refused  (temporary)        → retry at +10 s, +1 min, +10 min (FR-EM2)
          5xx such as 550 no such mailbox   (permanent)        → straight to email.send.dlq (FR-EM3)
      → after attempt 4 fails                                  → email.send.dlq, email_log "failed"

The retry queues keep the message's priority, so a code that has to retry is still sent before bulk mail
(FR-EM6). email_log gets one row per email: created on the first attempt, updated on every one after.

An admin's Retry (routes/notify/emails.py → retry_failed below) moves the message from email.send.dlq back into
email.send with the same event_id: if it was in fact sent already, processed_events skips it.

Run by the worker (worker.py): consume(...) below, until Ctrl+C.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import aiosmtplib
from cryptography.fernet import InvalidToken
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import SessionLocal
from database.models import EmailLog
from database.tenant import SYSTEM, use_context
from middleware.logs import get_logger
from services.messaging import rabbit
from services.messaging.events import Event
from services.notify.mailer import EMAIL_EVENT, EMAIL_QUEUE, KINDS, render, smtp_send, unseal

log = get_logger("services.notify.email_worker")

CONSUMER = "email"  # its name in processed_events
MAX_ATTEMPTS = 1 + len(EMAIL_QUEUE.retry_seconds)  # 4: the first try and three retries


class SendFailed(Exception):
    """A temporary failure: worth trying again later. The message is the mail server's answer."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def describe(exc: BaseException) -> tuple[bool, str]:
    """(permanent?, what to show in the log) for an error from smtp_send."""
    if isinstance(exc, aiosmtplib.SMTPRecipientsRefused) and exc.recipients:
        exc = exc.recipients[0]  # one SMTPRecipientRefused per address; we send to one
    if isinstance(exc, aiosmtplib.SMTPResponseException) and exc.code > 0:
        return 500 <= exc.code < 600, f"{exc.code} {exc.message}".strip()[:500]
    if isinstance(exc, (TimeoutError, aiosmtplib.SMTPTimeoutError)):
        return False, f"no answer within {config.SMTP_TIMEOUT_SECONDS:g} s"
    if isinstance(exc, aiosmtplib.SMTPConnectError) or isinstance(exc, ConnectionRefusedError):
        return False, "connection refused: the mail server isn't reachable"
    if isinstance(exc, (aiosmtplib.SMTPException, OSError)):
        return False, f"{type(exc).__name__}: {exc}"[:500]
    return True, f"{type(exc).__name__}: {exc}"[:500]  # a bug: retrying the same thing won't help


def _priority(payload: dict) -> int:
    """The priority it was sent with (older messages don't say: their template's)."""
    if isinstance(payload.get("priority"), int) and 0 <= payload["priority"] <= 10:
        return payload["priority"]
    return KINDS[payload["template"]].priority if payload.get("template") in KINDS else 0


async def _record(db: AsyncSession, event: Event, status: str, response: str, *, next_try: datetime | None = None,
                  sent: bool = False) -> None:
    """Writes this attempt to email_log: the row is created by the first attempt and updated by the rest."""
    payload = event.payload
    now = _now()
    values = {"status": status, "last_response": response[:500], "next_try_at": next_try, "updated_at": now,
              "sent_at": now if sent else None}
    await db.execute(
        insert(EmailLog)
        .values(event_id=event.event_id, company_id=event.company_id, user_id=payload.get("user_id"),
                template=str(payload.get("template", "?"))[:40], recipient=str(payload.get("to", "?"))[:320],
                priority=_priority(payload),
                attempts=1, created_at=now, **values)
        .on_conflict_do_update(index_elements=["event_id"], set_={**values, "attempts": EmailLog.attempts + 1})
    )


async def send(db: AsyncSession, event: Event) -> None:
    """The work for one message (inside handle_once's transaction, as "system" in the email's company)."""
    if event.type != EMAIL_EVENT:  # email.send is also bound to business events (user.*, report.ready …) for later phases
        log.info("No email for a %r event yet; skipped", event.type)
        return
    payload = event.payload
    template = payload.get("template")
    if template not in KINDS:
        raise rabbit.Permanent(f"unknown email template {template!r}")
    expires = payload.get("expires_at")
    if expires and _now() >= datetime.fromisoformat(expires):
        raise rabbit.Permanent("not sent: the code or link expired before the mail server took it (ask for a new one)")
    try:
        values = unseal(payload["sealed"])
    except (InvalidToken, KeyError, ValueError) as exc:
        raise rabbit.Permanent("can't open the sealed values (was JWT_SECRET changed?)") from exc

    subject, html_body, text_body = render(template, values)
    try:
        answer = await smtp_send(payload["to"], subject, html_body, text_body)
    except Exception as exc:
        permanent, response = describe(exc)
        raise (rabbit.Permanent(response) if permanent else SendFailed(response)) from exc
    await _record(db, event, "sent", answer, sent=True)
    log.info("Email %r sent to %s (event %s)", template, payload["to"], event.event_id)


async def on_failure(event: Event, attempt: int, error: BaseException, wait: int | None) -> None:
    """Writes a failed attempt to email_log (its own transaction: the work's was rolled back)."""
    if event.type != EMAIL_EVENT:
        return
    status = "retrying" if wait is not None else "failed"
    next_try = _now() + timedelta(seconds=wait) if wait is not None else None
    async with SessionLocal() as db:
        await use_context(db, event.company_id, None, SYSTEM)
        await _record(db, event, status, str(error) or type(error).__name__, next_try=next_try)
        await db.commit()
    if status == "failed":
        log.error("Email %r to %s failed for good after attempt %d: %s", event.payload.get("template"),
                  event.payload.get("to"), attempt, error)


async def consume(stop: asyncio.Event) -> None:
    """Sends emails until `stop` is set (the worker runs this)."""
    await rabbit.consume(EMAIL_QUEUE, CONSUMER, send, stop, prefetch=config.EMAIL_PREFETCH, on_failure=on_failure)


# ---------- an admin's Retry ----------


async def retry_failed(db: AsyncSession, email_ids: list[int] | None = None) -> dict:
    """Puts failed emails (these ids, or every failed one the caller can see) back into email.send, from
    email.send.dlq, same event_id. Row-level security limits it to the admin's company.
    Returns {"retried": [...ids], "missing": [...ids]}: missing = no longer in the dead-letter queue."""
    query = select(EmailLog.id, EmailLog.event_id).where(EmailLog.status == "failed")
    if email_ids is not None:
        query = query.where(EmailLog.id.in_(email_ids))
    rows = (await db.execute(query.order_by(EmailLog.id))).all()
    moved = await rabbit.retry_dead(EMAIL_QUEUE, [row.event_id for row in rows])
    retried = [row.id for row in rows if row.event_id in moved]
    missing = [row.id for row in rows if row.event_id not in moved]
    if retried:
        # Only rows still "failed". The emails are back in email.send already, so the worker may have taken one and
        # written its new state ("sent", or "retrying" if the mail server is still down) in the moment since: that
        # must stand. Without this, a delivered email could show as queued for good (found by the Module 4 mail
        # drill, AC24).
        await db.execute(update(EmailLog).where(EmailLog.id.in_(retried), EmailLog.status == "failed")
                         .values(status="queued", attempts=0, next_try_at=None, updated_at=func.now()))
    if missing:
        await db.execute(update(EmailLog).where(EmailLog.id.in_(missing))
                         .values(last_response="can't retry: no longer in the dead-letter queue", updated_at=func.now()))
    await db.commit()
    return {"retried": retried, "missing": missing}


async def code_email_failed(db: AsyncSession, user_id: int, since: datetime) -> bool:
    """True if the email with this person's current sign-in code (made at `since`) failed for good (FR-EM6).
    Runs in the person's own context: they may see their own email_log rows."""
    status = await db.scalar(select(EmailLog.status)
                             .where(EmailLog.user_id == user_id, EmailLog.template == "otp", EmailLog.created_at >= since)
                             .order_by(EmailLog.id.desc()).limit(1))
    return status == "failed"
