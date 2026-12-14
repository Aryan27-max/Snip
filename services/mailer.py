"""Sends every email over SMTP. All of them go to the user's PERSONAL email, because the
company email (ag2045@oracle.com) is generated and has no real inbox.

    send_invite_email            → "You're invited": the activation link
    send_welcome_email           → "Your account is active": tells them their company email
    send_otp_email               → the 6-digit login code
    send_reset_email             → the "forgot password" link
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


async def send_invite_email(user: User, link: str, invited_by: str | None) -> None:
    who = f"{invited_by} invited you" if invited_by else "You registered"
    html_body = INVITE_TEMPLATE.substitute(
        **_names(user), who=html.escape(who), link=html.escape(link), hours=config.INVITE_LINK_HOURS
    )
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"{who} to {user.company.name} on Snip. Open this link to set your password and activate your account:\n\n"
        f"{link}\n\n"
        f"The link works once and expires in {config.INVITE_LINK_HOURS} hours.\n"
    )
    await send_email(user.personal_email, f"Activate your {user.company.name} account", html_body, text_body)


async def send_welcome_email(user: User) -> None:
    html_body = WELCOME_TEMPLATE.substitute(**_names(user), company_email=html.escape(user.company_email))
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"Your {user.company.name} account is active.\n"
        f"Log in with your company email: {user.company_email}\n"
        "Each login asks for your password and then a code we email to this address.\n"
    )
    await send_email(user.personal_email, f"Welcome to {user.company.name}: your login email", html_body, text_body)


async def send_otp_email(user: User, code: str) -> None:
    html_body = OTP_TEMPLATE.substitute(**_names(user), code=code, minutes=config.OTP_MINUTES)
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"Your Snip login code is: {code}\n\n"
        f"It expires in {config.OTP_MINUTES} minutes and works once.\n"
        "If you didn't try to log in, someone has your password: change it.\n"
    )
    await send_email(user.personal_email, f"{code} is your Snip login code", html_body, text_body)


async def send_reset_email(user: User, link: str) -> None:
    html_body = RESET_TEMPLATE.substitute(**_names(user), link=html.escape(link), minutes=config.RESET_LINK_MINUTES)
    text_body = (
        f"Hi {user.full_name},\n\n"
        "Someone asked to reset your Snip password. Open this link to choose a new one:\n\n"
        f"{link}\n\n"
        f"It expires in {config.RESET_LINK_MINUTES} minutes and works once.\n"
        "Didn't ask for this? Ignore this email. Your password stays the same.\n"
    )
    await send_email(user.personal_email, "Reset your Snip password", html_body, text_body)


async def send_password_changed_email(user: User, when: str) -> None:
    html_body = CHANGED_TEMPLATE.substitute(**_names(user), when=when)
    text_body = (
        f"Hi {user.full_name},\n\n"
        f"The password for your Snip account was changed on {when}.\n"
        "If this wasn't you, use Forgot password right away and tell your company admin.\n"
    )
    await send_email(user.personal_email, "Your Snip password was changed", html_body, text_body)
