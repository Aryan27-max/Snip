"""Sends every email over SMTP, to the person's work email (riya@acme.in).

    send_invite_email            → "You're invited": the activation link
    send_welcome_email           → "Your account is active": the email to sign in with
    send_otp_email               → the 6-digit code: confirming a sign-up, or finishing a sign-in
    send_reset_email             → an admin's "choose a new password" link
    send_password_changed_email  → "your password was changed"
"""

import html
from email.message import EmailMessage
from pathlib import Path
from string import Template

import aiosmtplib

import config
from database.models import User
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.mailer")

TEMPLATES = Path(__file__).parent.parent / "templates"


def _template(name: str) -> Template:
    return Template((TEMPLATES / name).read_text())


INVITE_TEMPLATE = _template("invite_email.html")
WELCOME_TEMPLATE = _template("welcome_email.html")
OTP_TEMPLATE = _template("otp_email.html")
RESET_TEMPLATE = _template("reset_email.html")
CHANGED_TEMPLATE = _template("password_changed_email.html")


async def send_email(to: str, subject: str, html_body: str, text_body: str) -> None:
    """Sends one email with an HTML version and a plain-text version."""
    message = EmailMessage()
    message["From"] = config.SMTP_FROM
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text_body)  # for email apps that don't show HTML
    message.add_alternative(html_body, subtype="html")  # what most people see

    try:
        await aiosmtplib.send(
            message,
            hostname=config.SMTP_HOST,
            port=config.SMTP_PORT,
            username=config.SMTP_USER or None,
            password=config.SMTP_PASSWORD or None,
            start_tls=config.SMTP_STARTTLS,
            timeout=10,
        )
    except (aiosmtplib.SMTPException, OSError, TimeoutError) as exc:
        # The mail server is down, refused us, or was too slow. Full reason in the log, not in the reply.
        log.error("Email %r to %s failed: %r", subject, to, exc)
        raise AppError(503, "EMAIL_NOT_SENT", "We couldn't send the email. Please try again later.") from exc
    except Exception as exc:  # a bug while sending, e.g. a bad SMTP_PORT value
        log.exception("Email %r to %s crashed", subject, to, exc_info=exc)
        raise AppError(503, "EMAIL_NOT_SENT", "We couldn't send the email. Please try again later.") from exc
    log.info("Email %r sent to %s", subject, to)


def _names(user: User) -> dict:
    """The name and company for templates. Escaped, because users type them."""
    return {"name": html.escape(user.full_name), "company": html.escape(user.company.name)}


def render_invite_email(*, full_name: str, company: str, role: str, invited_by: str, link: str, hours: int,
                        note: str | None) -> tuple[str, str, str]:
    """(subject, html, text) of the invite email. Used to send it and to show the admin a preview.
    Everything typed by people (names, the note) is escaped: no user input is rendered as HTML."""
    from services.magic_link import hours_text  # here, to avoid a circular import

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


async def send_welcome_email(user: User) -> None:
    html_body = WELCOME_TEMPLATE.substitute(**_names(user), email=html.escape(user.email))
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"Your {user.company.name} account is active.\n"
        f"Sign in with your work email: {user.email}\n"
        "Each sign-in asks for your password and then a code we email to this address.\n"
    )
    await send_email(user.email, f"Welcome to {user.company.name} on Snip", html_body, text_body)


OTP_WORDING = {
    # purpose: (what the code is for, "didn't ask?" line, subject)
    "signin": ("sign in to", "Didn't try to sign in? Ignore this email: nobody can sign in without this code.", "sign-in code"),
    "second_step": ("finish signing in to", "If you didn't try to sign in, someone has your password: reset it now.", "sign-in code"),
    "google_step": ("finish signing in with Google to", "If you didn't try to sign in, tell your company admin.", "sign-in code"),
    "reset": ("reset your password for", "Didn't ask for this? Ignore this email: your password stays the same.", "password reset code"),
    "signup": ("confirm your email and create", "Didn't sign up for Snip? Ignore this email: nothing is created without this code.", "verification code"),
}


async def send_otp_email(user: User, code: str, purpose: str = "signin") -> None:
    action, warning, label = OTP_WORDING[purpose]
    intro = f"Use this code to {action} <b>{html.escape(user.company.name)}</b>:"
    html_body = OTP_TEMPLATE.substitute(**_names(user), code=code, minutes=config.OTP_MINUTES, intro=intro, warning=warning)
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"Use this code to {action} {user.company.name}: {code}\n\n"
        f"It expires in {config.OTP_MINUTES} minutes and works once.\n"
        f"{warning}\n"
    )
    await send_email(user.email, f"{code} is your Snip {label}", html_body, text_body)


async def send_reset_email(user: User, link: str, sent_by: str) -> None:
    html_body = RESET_TEMPLATE.substitute(**_names(user), link=html.escape(link), minutes=config.RESET_LINK_MINUTES,
                                          sent_by=html.escape(sent_by))
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"{sent_by}, your {user.company.name} admin, sent you a link to choose a new Snip password:\n\n"
        f"{link}\n\n"
        f"It expires in {config.RESET_LINK_MINUTES} minutes and works once.\n"
        f"Not expecting this? Ask {sent_by} about it. Until you use the link, your password stays the same.\n"
    )
    await send_email(user.email, "Reset your Snip password", html_body, text_body)


async def send_password_changed_email(user: User, when: str) -> None:
    html_body = CHANGED_TEMPLATE.substitute(**_names(user), when=when)
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"The password for your Snip account was changed on {when}.\n"
        "If this wasn't you, use Forgot password right away and tell your company admin.\n"
    )
    await send_email(user.email, "Your Snip password was changed", html_body, text_body)
