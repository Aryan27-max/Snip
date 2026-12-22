"""Builds the HTML pages that emailed links open (the browser does a GET when a link is clicked), and the
public pages around short links: 404, 410, 429, 503 and the + preview (routes/links/redirects.py)."""

import html
import re
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

from fastapi.responses import HTMLResponse

import config
from database.models import MagicLink
from middleware.errors import AppError
from services.auth.magic_link import time_left_text

TEMPLATES = Path(__file__).parents[2] / "templates"
SET_PASSWORD_PAGE = Template((TEMPLATES / "set_password_page.html").read_text())
INVALID_PAGE = Template((TEMPLATES / "link_invalid.html").read_text())
SHORT_LINK_PAGE = Template((TEMPLATES / "short_link_page.html").read_text())
PREVIEW_PAGE = Template((TEMPLATES / "link_preview.html").read_text())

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

# Added under a made-up or replaced link's message. (Used, revoked and expired links already say what to do.)
INVALID_HINT = {
    "invite": "Ask your company admin to send you a new invite.",
    "reset": "Ask your company admin for a new link, or use 'Forgot password' on the sign-in page.",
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
    hint = INVALID_HINT[purpose] if error.error.endswith("_LINK_INVALID") else ""
    page = INVALID_PAGE.substitute(message=html.escape(error.message), hint=hint)
    return HTMLResponse(page, status_code=error.status_code)


# ---------- The public pages around short links ----------
# Anyone can open these, and the code in the address is whatever they typed: every value is escaped, and the
# pages have no scripts, so the strictest content security policy fits.
PUBLIC_PAGE_HEADERS = {
    "Cache-Control": "no-store",  # FR-R3: a 404 is never cached; a restored link must work again at once
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _shown(code: str) -> str:
    """localhost:8000/diwali-mix, escaped and cut short (a made-up code could be anything, and long)."""
    host = re.sub(r"^https?://", "", config.SHORT_LINK_BASE_URL)
    return html.escape(f"{host}/{code[:60]}")


def _short_link_page(status: int, label: str, title: str, heading: str, message: str, headers: dict | None = None) -> HTMLResponse:
    page = SHORT_LINK_PAGE.substitute(status=f"{status} · {label}", title=title, heading=heading, message=message,
                                      home=html.escape(config.APP_BASE_URL))
    return HTMLResponse(page, status_code=status, headers={**PUBLIC_PAGE_HEADERS, **(headers or {})})


def not_found_page(code: str) -> HTMLResponse:
    return _short_link_page(404, "Not found", "Link not found", "This link doesn't exist",
                            f"<b>{_shown(code)}</b> isn't a Snip link. Check the spelling: short links are easy to mistype.")


def gone_page(code: str) -> HTMLResponse:
    return _short_link_page(410, "Removed", "Link turned off", "This link was turned off",
                            f"The owner of <b>{_shown(code)}</b> moved it to Trash. It may come back if they restore it "
                            f"within {config.TRASH_DAYS} days.")


def too_many_page(wait: int) -> HTMLResponse:
    return _short_link_page(429, "Too many requests", "Too many requests", "Slow down a little",
                            f"Too many links were opened from your network in the last minute. Please wait {wait} seconds "
                            "and try again.", headers={"Retry-After": str(wait)})


def unavailable_page() -> HTMLResponse:
    return _short_link_page(503, "Unavailable", "Try again soon", "We couldn't open this link",
                            "Snip is having trouble right now. Please try again in a moment.", headers={"Retry-After": "30"})


def preview_page(code: str, destination: str, company: str, domain: str) -> HTMLResponse:
    page = PREVIEW_PAGE.substitute(
        short=_shown(code),
        destination=html.escape(destination),
        company=html.escape(company),
        domain=html.escape(domain),
        host=html.escape(urlsplit(destination).hostname or destination),
        href=html.escape(f"{config.SHORT_LINK_BASE_URL}/{code}"),  # through the short link, so it's counted
    )
    return HTMLResponse(page, headers=PUBLIC_PAGE_HEADERS)
