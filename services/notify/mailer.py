"""Emails: the API puts them on RabbitMQ, the worker sends them (Phase 17; PRD FR-EM1–EM6, FR-N3).

    send_invite_email            → "You're invited": the activation link                       priority 5
    send_welcome_email           → "Your account is active": the email to sign in with          priority 5
    send_otp_email               → the 6-digit code: confirming a sign-up, or finishing a sign-in  priority 9
    send_reset_email             → an admin's "choose a new password" link                       priority 9
    send_password_changed_email  → "your password was changed"                                   priority 5
    send_digest_email            → a summary of your links' clicks                               priority 1

HOW AN EMAIL TRAVELS
  1. The route calls send_otp_email(...) etc. That publishes one "email.send" message straight to the
     email.send queue, with a priority: sign-in codes and resets (9) jump ahead of bulk mail like digests (1),
     so a code never waits behind 500 digests (FR-N3). The request doesn't wait for the mail server.
  2. The worker (services/notify/email_worker.py) renders the template, sends it over SMTP (10 s timeout), and writes
     each attempt to email_log. Temporary failures retry at +10 s, +1 min, +10 min; then email.send.dlq.
  3. An admin sees it all on the Email log page, and can Retry a failed email (routes/notify/emails.py).

SECRETS STAY SEALED. A code or a one-time link must not sit readable in RabbitMQ (its disk, its management UI,
its dead-letter queue) or in email_log. So the template's values travel encrypted (Fernet: AES + HMAC) in
"sealed", with a key derived from JWT_SECRET; only the worker opens them, right before rendering. The message
shows only the template name, the recipient and the person's id.

IF RABBITMQ IS DOWN the email is sent directly, from the request, as before Phase 17 (503 if that fails too),
and RabbitMQ is skipped for RABBIT_RETRY_SECONDS so every sign-in doesn't wait for it.
"""

import asyncio
import base64
import html
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import lru_cache
from pathlib import Path
from string import Template

import aiosmtplib
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import config
from database.models import User
from middleware.errors import AppError
from middleware.logs import get_logger
from services.messaging import rabbit
from services.messaging.events import Event, new_event

log = get_logger("services.notify.mailer")

TEMPLATES = Path(__file__).parents[2] / "templates"


def _template(name: str) -> Template:
    return Template((TEMPLATES / name).read_text())


INVITE_TEMPLATE = _template("invite_email.html")
WELCOME_TEMPLATE = _template("welcome_email.html")
OTP_TEMPLATE = _template("otp_email.html")
RESET_TEMPLATE = _template("reset_email.html")
CHANGED_TEMPLATE = _template("password_changed_email.html")
DIGEST_TEMPLATE = _template("digest_email.html")
NOTICE_TEMPLATE = _template("notice_email.html")

EMAIL_EVENT = "email.send"  # the message type, and the queue it's published to
EMAIL_QUEUE = next(queue for queue in rabbit.QUEUES if queue.name == "email.send")


async def smtp_send(to: str, subject: str, html_body: str, text_body: str) -> str:
    """Sends one email (an HTML version and a plain-text version) and returns the mail server's answer, e.g.
    "250 OK". Raises the SMTP error as it is (the worker tells a 4xx from a 5xx); times out after 10 s."""
    message = EmailMessage()
    message["From"] = config.SMTP_FROM
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text_body)  # for email apps that don't show HTML
    message.add_alternative(html_body, subtype="html")  # what most people see
    _errors, answer = await aiosmtplib.send(
        message,
        hostname=config.SMTP_HOST,
        port=config.SMTP_PORT,
        username=config.SMTP_USER or None,
        password=config.SMTP_PASSWORD or None,
        start_tls=config.SMTP_STARTTLS,
        timeout=config.SMTP_TIMEOUT_SECONDS,
    )
    return f"250 {answer}".strip()[:500]


async def send_email(to: str, subject: str, html_body: str, text_body: str) -> None:
    """Sends one email now, from the request (only when RabbitMQ is down). 503 if the mail server fails."""
    try:
        await smtp_send(to, subject, html_body, text_body)
    except (aiosmtplib.SMTPException, OSError, TimeoutError) as exc:
        # The mail server is down, refused us, or was too slow. Full reason in the log, not in the reply.
        log.error("Email %r to %s failed: %r", subject, to, exc)
        raise AppError(503, "EMAIL_NOT_SENT", "We couldn't send the email. Please try again later.") from exc
    except Exception as exc:  # a bug while sending, e.g. a bad SMTP_PORT value
        log.exception("Email %r to %s crashed", subject, to, exc_info=exc)
        raise AppError(503, "EMAIL_NOT_SENT", "We couldn't send the email. Please try again later.") from exc
    log.info("Email %r sent to %s (directly)", subject, to)


# ---------- sealing the secrets in a message ----------


@lru_cache(maxsize=4)
def _fernet(secret: str) -> Fernet:
    """An encryption key of its own, derived from JWT_SECRET (HKDF), so no new secret has to be managed.
    Changing JWT_SECRET makes emails still in a queue unreadable: they fail as permanent, with that reason."""
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"snip email.send sealed values").derive(secret.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def seal(values: dict) -> str:
    return _fernet(config.JWT_SECRET).encrypt(json.dumps(values).encode()).decode()


def unseal(token: str) -> dict:
    """The template's values. Raises cryptography.fernet.InvalidToken if the token was changed or the key differs."""
    return json.loads(_fernet(config.JWT_SECRET).decrypt(token.encode()))


def render_invite_email(*, full_name: str, company: str, role: str, invited_by: str, link: str, hours: int,
                        note: str | None) -> tuple[str, str, str]:
    """(subject, html, text) of the invite email. Used to send it and to show the admin a preview.
    Everything typed by people (names, the note) is escaped: no user input is rendered as HTML."""
    from services.auth.magic_link import hours_text  # here, to avoid a circular import

    expires = hours_text(hours)
    note_block = ""
    if note:
        quoted = html.escape(note).replace("\n", "<br>")
        note_block = (
            '<tr><td style="padding-top:16px;"><div style="border-left:3px solid #3b3bd6;background:#f4f4fb;'
            f'padding:10px 14px;font-size:14px;color:#333333;line-height:1.5;"><b>{html.escape(invited_by)} wrote:</b><br>{quoted}</div></td></tr>'
        )
    html_body = INVITE_TEMPLATE.substitute(
        name=html.escape(full_name), company=html.escape(company), who=html.escape(f"{invited_by} invited you"),
        role=html.escape(role), link=html.escape(link), expires=expires, note_block=note_block,
    )
    text_body = (
        f"Hi {full_name},\n\n"
        f"{invited_by} invited you to {company} on Snip as a {role}. Open this link to set your password and activate your account:\n\n"
        f"{link}\n\n"
        + (f"{invited_by} wrote: {note}\n\n" if note else "")
        + f"The link works once and expires in {expires}.\n"
        "Not expecting this? Ignore this email and nothing happens.\n\nSnip · Chennai, India\n"
    )
    return f"{invited_by} invited you to {company} on Snip", html_body, text_body


async def send_invite_email(user: User, link: str, invited_by: str, hours: int, note: str | None = None) -> None:
    subject, html_body, text_body = render_invite_email(
        full_name=user.full_name, company=user.company.name, role=user.role.name, invited_by=invited_by,
        link=link, hours=hours, note=note,
    )
    await send_email(user.email, subject, html_body, text_body)


def render_welcome_email(*, name: str, company: str, email: str) -> tuple[str, str, str]:
    html_body = WELCOME_TEMPLATE.substitute(name=html.escape(name), company=html.escape(company), email=html.escape(email))
    text_body = (
        f"Hi {name},\n\n"
        f"Your {company} account is active.\n"
        f"Sign in with your work email: {email}\n"
        "Each sign-in asks for your password and then a code we email to this address.\n"
    )
    return f"Welcome to {company} on Snip", html_body, text_body


OTP_WORDING = {
    # purpose: (what the code is for, "didn't ask?" line, subject)
    "signin": ("sign in to", "Didn't try to sign in? Ignore this email: nobody can sign in without this code.", "sign-in code"),
    "second_step": ("finish signing in to", "If you didn't try to sign in, someone has your password: reset it now.", "sign-in code"),
    "google_step": ("finish signing in with Google to", "If you didn't try to sign in, tell your company admin.", "sign-in code"),
    "reset": ("reset your password for", "Didn't ask for this? Ignore this email: your password stays the same.", "password reset code"),
    "signup": ("confirm your email and create", "Didn't sign up for Snip? Ignore this email: nothing is created without this code.", "verification code"),
}


def render_otp_email(*, name: str, company: str, code: str, purpose: str, minutes: int) -> tuple[str, str, str]:
    action, warning, label = OTP_WORDING[purpose]
    intro = f"Use this code to {action} <b>{html.escape(company)}</b>:"
    html_body = OTP_TEMPLATE.substitute(name=html.escape(name), company=html.escape(company), code=html.escape(code),
                                        minutes=minutes, intro=intro, warning=warning)
    text_body = (
        f"Hi {name},\n\n"
        f"Use this code to {action} {company}: {code}\n\n"
        f"It expires in {minutes} minutes and works once.\n"
        f"{warning}\n"
    )
    return f"{code} is your Snip {label}", html_body, text_body


def render_reset_email(*, name: str, company: str, link: str, sent_by: str, minutes: int) -> tuple[str, str, str]:
    html_body = RESET_TEMPLATE.substitute(name=html.escape(name), company=html.escape(company), link=html.escape(link),
                                          minutes=minutes, sent_by=html.escape(sent_by))
    text_body = (
        f"Hi {name},\n\n"
        f"{sent_by}, your {company} admin, sent you a link to choose a new Snip password:\n\n"
        f"{link}\n\n"
        f"It expires in {minutes} minutes and works once.\n"
        f"Not expecting this? Ask {sent_by} about it. Until you use the link, your password stays the same.\n"
    )
    return "Reset your Snip password", html_body, text_body


def render_password_changed_email(*, name: str, company: str, when: str) -> tuple[str, str, str]:
    html_body = CHANGED_TEMPLATE.substitute(name=html.escape(name), company=html.escape(company), when=html.escape(when))
    text_body = (
        f"Hi {name},\n\n"
        f"The password for your Snip account was changed on {when}.\n"
        "If this wasn't you, use Forgot password right away and tell your company admin.\n"
    )
    return "Your Snip password was changed", html_body, text_body


def render_notice_email(*, name: str, company: str, title: str, body: str, link: str) -> tuple[str, str, str]:
    """A notification someone chose to get by email (Phase 20, services/notify/notifications.py): its title and text."""
    html_body = NOTICE_TEMPLATE.substitute(name=html.escape(name), company=html.escape(company), title=html.escape(title),
                                           body=html.escape(body), link=html.escape(link, quote=True))
    text_body = f"Hi {name},\n\n{title}\n{body}\n\nOpen Snip: {link}\n\nYou can turn these emails off on the Notifications page.\n"
    return title, html_body, text_body


def render_digest_email(*, name: str, company: str, period: str, links: list[list]) -> tuple[str, str, str]:
    """links: [[code, clicks], ...]"""
    rows = "".join(f'<tr><td>/{html.escape(str(code))}</td><td align="right">{int(clicks):,}</td></tr>' for code, clicks in links)
    rows = rows or '<tr><td colspan="2" style="color:#666666;">No clicks yet.</td></tr>'
    html_body = DIGEST_TEMPLATE.substitute(name=html.escape(name), company=html.escape(company), period=html.escape(period), rows=rows)
    lines = "\n".join(f"  /{code}: {int(clicks):,} clicks" for code, clicks in links) or "  No clicks yet."
    text_body = f"Hi {name},\n\nHere is how your {company} links did {period}:\n\n{lines}\n"
    return f"Your Snip links {period}", html_body, text_body


@dataclass(frozen=True)
class Kind:
    priority: int  # 0–10 on email.send: higher is sent first (FR-N3)
    render: Callable[..., tuple[str, str, str]]  # values → (subject, html, text)


KINDS = {
    "otp": Kind(9, render_otp_email),  # security mail: never behind bulk mail
    "reset": Kind(9, render_reset_email),
    "invite": Kind(5, render_invite_email),
    "welcome": Kind(5, render_welcome_email),
    "password_changed": Kind(5, render_password_changed_email),
    "notice": Kind(5, render_notice_email),  # a notification by email (Phase 20)
    "digest": Kind(1, render_digest_email),  # bulk
}


def render(template: str, values: dict) -> tuple[str, str, str]:
    return KINDS[template].render(**values)


# ---------- queueing ----------

async def _publish(event, priority: int) -> None:
    """Straight to the email.send queue (the default exchange). Tests swap this for an in-memory outbox."""
    await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key=EMAIL_QUEUE.name, priority=priority)


def email_event(user: User, template: str, values: dict, expires_at: datetime | None = None,
                event_id: str | None = None, priority: int | None = None) -> Event:
    """The email.send message for one email to this person. Its values are sealed (encrypted): RabbitMQ never holds
    a readable code or link. event_id: give one to make the same email twice impossible (the worker sends an
    event_id once); the notification worker derives it from the event it tells about. priority: the template's,
    unless given (the email log shows the one it was sent with)."""
    payload = {"template": template, "to": user.email, "user_id": user.id, "sealed": seal(values),
               "expires_at": expires_at.isoformat() if expires_at else None,
               "priority": KINDS[template].priority if priority is None else priority}
    event = new_event(EMAIL_EVENT, user.company_id, payload)
    return event.model_copy(update={"event_id": event_id}) if event_id else event


async def queue_email(user: User, template: str, values: dict, expires_at: datetime | None = None) -> str | None:
    """Publishes one email.send message for this person and returns its event_id (None if it was sent directly
    because RabbitMQ is down). expires_at: don't send it after this (a sign-in code that has expired)."""
    kind = KINDS[template]
    event = email_event(user, template, values, expires_at)
    if not rabbit.seems_down():  # after a failure, skip RabbitMQ for RABBIT_RETRY_SECONDS
        try:
            await asyncio.wait_for(_publish(event, kind.priority), timeout=config.BROKER_TIMEOUT_SECONDS)
            log.info("Email %r to %s queued (event %s, priority %d)", template, user.email, event.event_id, kind.priority)
            return event.event_id
        except Exception as exc:
            rabbit.mark_down()
            log.warning("RabbitMQ didn't take the %r email (%r); sending it directly", template, exc)
    await send_email(user.email, *render(template, values))  # 503 if the mail server fails too
    return None


async def send_invite_email(user: User, link: str, invited_by: str, hours: int, note: str | None = None) -> None:
    await queue_email(user, "invite", {"full_name": user.full_name, "company": user.company.name, "role": user.role.name,
                                       "invited_by": invited_by, "link": link, "hours": hours, "note": note})


async def send_welcome_email(user: User) -> None:
    await queue_email(user, "welcome", {"name": user.full_name, "company": user.company.name, "email": user.email})


async def send_otp_email(user: User, code: str, purpose: str = "signin") -> None:
    assert purpose in OTP_WORDING, purpose
    expires = datetime.now(timezone.utc) + timedelta(minutes=config.OTP_MINUTES)
    await queue_email(user, "otp", {"name": user.full_name, "company": user.company.name, "code": code, "purpose": purpose,
                                    "minutes": config.OTP_MINUTES}, expires_at=expires)


async def send_reset_email(user: User, link: str, sent_by: str) -> None:
    expires = datetime.now(timezone.utc) + timedelta(minutes=config.RESET_LINK_MINUTES)
    await queue_email(user, "reset", {"name": user.full_name, "company": user.company.name, "link": link, "sent_by": sent_by,
                                      "minutes": config.RESET_LINK_MINUTES}, expires_at=expires)


async def send_password_changed_email(user: User, when: str) -> None:
    await queue_email(user, "password_changed", {"name": user.full_name, "company": user.company.name, "when": when})


async def queue_notice(user: User, title: str, body: str, path: str, event_id: str, bulk: bool = False) -> None:
    """A notification by email (Phase 20), from the notification worker. No direct-send fallback here: if RabbitMQ
    is down this raises, and the worker's own message is retried later. The fixed event_id means a retry
    can't send it twice. bulk: as low as digests (report emails, FR-N3)."""
    values = {"name": user.full_name, "company": user.company.name, "title": title, "body": body,
              "link": f"{config.APP_BASE_URL}{path}"}
    priority = KINDS["digest"].priority if bulk else KINDS["notice"].priority
    await asyncio.wait_for(_publish(email_event(user, "notice", values, event_id=event_id, priority=priority), priority),
                           timeout=config.BROKER_TIMEOUT_SECONDS)


async def send_digest_email(user: User, period: str, links: list[tuple[str, int]]) -> None:
    """Bulk mail (priority 1). Nothing sends it on a schedule yet (weekly reports, Phase 21, are emailed as notices)."""
    await queue_email(user, "digest", {"name": user.full_name, "company": user.company.name, "period": period,
                                       "links": [[code, clicks] for code, clicks in links]})
