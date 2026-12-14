"""Builds the HTML pages that emailed links open (the browser does a GET when a link is clicked)."""

import html
from pathlib import Path
from string import Template

from fastapi.responses import HTMLResponse

from database.models import MagicLink
from middleware.errors import AppError
from services.magic_link import time_left_text

TEMPLATES = Path(__file__).parent.parent / "templates"
SET_PASSWORD_PAGE = Template((TEMPLATES / "set_password_page.html").read_text())
INVALID_PAGE = Template((TEMPLATES / "link_invalid.html").read_text())

# The words that differ between the invite page and the reset page.
PAGE_TEXT = {
    "invite": {
        "heading": "Activate your account",
        "password_label": "Password",
        "button": "Activate my account",
        "action": "/auth/activate",
        "password_field": "password",
    },
    "reset": {
        "heading": "Choose a new password",
        "password_label": "New password",
        "button": "Save new password",
        "action": "/auth/reset-password",
        "password_field": "new_password",
    },
}

INVALID_HINT = {
    "invite": "Ask your company admin to send you a new invite.",
    "reset": "Ask for a new link with POST /auth/forgot-password.",
}


def set_password_page(link: MagicLink, token: str) -> HTMLResponse:
    user = link.user
    who = f"<b>{html.escape(user.full_name)}</b> at <b>{html.escape(user.company.name)}</b>."
    intro = f"Hi {who} Choose a password to finish setting up." if link.purpose == "invite" else f"For {who}"
    page = SET_PASSWORD_PAGE.substitute(
        **PAGE_TEXT[link.purpose],
        intro=intro,
        time_left=time_left_text(link),
        token=html.escape(token),  # already checked: it matched a stored link, so it's only URL-safe characters
    )
    return HTMLResponse(page)


def invalid_link_page(error: AppError, purpose: str) -> HTMLResponse:
    page = INVALID_PAGE.substitute(message=html.escape(error.message), hint=INVALID_HINT[purpose])
    return HTMLResponse(page, status_code=error.status_code)
