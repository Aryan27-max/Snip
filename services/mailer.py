"""Sends emails over SMTP: the login code, the password reset link, and "your password was changed"."""

import html
from email.message import EmailMessage
from pathlib import Path
from string import Template

import aiosmtplib

import config
from database.models import User
from middleware.errors import AppError

TEMPLATES = Path(__file__).parent.parent / "templates"
OTP_TEMPLATE = Template((TEMPLATES / "otp_email.html").read_text())
RESET_TEMPLATE = Template((TEMPLATES / "reset_email.html").read_text())
CHANGED_TEMPLATE = Template((TEMPLATES / "password_changed_email.html").read_text())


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
    except (aiosmtplib.SMTPException, OSError) as exc:
        print(f"Email to {to} failed: {exc!r}")  # full reason in the terminal, not in the reply
        raise AppError(503, "EMAIL_NOT_SENT", "We couldn't send the login code email. Please try again later.")


async def send_otp_email(user: User, code: str) -> None:
    html_body = OTP_TEMPLATE.substitute(
        username=html.escape(user.username),  # escape: the username is typed by users
        company=html.escape(user.company.name),
        code=code,
        minutes=config.OTP_MINUTES,
    )
    text_body = (
        f"Hi {user.username},\n\n"
        f"Your Alpha Auth login code is: {code}\n\n"
        f"It expires in {config.OTP_MINUTES} minutes and works once.\n"
        "If you didn't try to log in, someone has your password: change it.\n"
    )
    await send_email(user.email, f"{code} is your Alpha Auth login code", html_body, text_body)


async def send_reset_email(user: User, link: str) -> None:
    html_body = RESET_TEMPLATE.substitute(
        username=html.escape(user.username),
        company=html.escape(user.company.name),
        link=html.escape(link),
        minutes=config.RESET_LINK_MINUTES,
    )
    text_body = (
        f"Hi {user.username},\n\n"
        "Someone asked to reset your Alpha Auth password. Open this link to choose a new one:\n\n"
        f"{link}\n\n"
        f"It expires in {config.RESET_LINK_MINUTES} minutes and works once.\n"
        "Didn't ask for this? Ignore this email. Your password stays the same.\n"
    )
    await send_email(user.email, "Reset your Alpha Auth password", html_body, text_body)


async def send_password_changed_email(user: User, when: str) -> None:
    html_body = CHANGED_TEMPLATE.substitute(
        username=html.escape(user.username), company=html.escape(user.company.name), when=when
    )
    text_body = (
        f"Hi {user.username},\n\n"
        f"The password for your Alpha Auth account was changed on {when}.\n"
        "If this wasn't you, use Forgot password right away and tell your company admin.\n"
    )
    await send_email(user.email, "Your Alpha Auth password was changed", html_body, text_body)
