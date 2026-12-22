"""The rules for a short link's code, destination and tags (PRD v1.1 FR-L1, FR-L2, FR-T5).

    new_code()                 7 random base62 characters: "aZ3k9Qp"      (62^7 ≈ 3.5 trillion)
    check_alias(alias, short)  a custom code: letters, numbers, hyphens; 4-40 characters, or 1-3 for
                               coordinators; not a reserved word
    check_destination(url)     http or https, with a host, no "user:password@", not a Snip short link
    clean_tags(tags)           lower-case words like "diwali" or "social-media", at most 10

Codes are global across all companies, and short links are answered by FastAPI at the root of
SHORT_LINK_BASE_URL. So every first path segment the API itself uses (auth, users, docs…) must be
reserved, or a link could hide an API route. tests/links/test_links.py checks that list against the app.
"""

import re
import secrets
import string
from urllib.parse import urlsplit

import config
from middleware.errors import AppError

ALPHABET = string.ascii_letters + string.digits  # base62
CODE_LENGTH = 7
ALIAS_MIN, ALIAS_MAX = 4, 40  # members; coordinators may go down to 1 (Action.SHORT_ALIAS)
DESTINATION_MAX = 2048
TITLE_MAX = 200
TAG_MAX, TAGS_MAX = 30, 10

# Letters, numbers and hyphens; starts and ends with a letter or number ("dw26-ig", not "-x" or "x-").
ALIAS_SHAPE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
TAG_SHAPE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")

RESERVED = frozenset({
    # The API's own paths (main.py's routers, plus FastAPI's docs)
    "auth", "users", "invites", "companies", "workspaces", "links", "cloud", "oauth", "rbac", "health",
    "notifications", "reports", "docs", "redoc", "openapi.json", "well-known",
    # Words people would expect to be pages, or that look official
    "admin", "api", "app", "login", "logout", "signin", "signup", "register", "account", "accounts", "settings",
    "home", "dashboard", "help", "support", "about", "contact", "terms", "privacy", "security", "status",
    "trash", "shared", "share", "stats", "preview", "qr", "new", "edit", "static", "assets", "public",
    "favicon", "robots", "sitemap", "www", "mail", "email", "snip", "password", "reset", "verify",
    "billing", "null", "undefined", "notification", "notices", "audit",
})


def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


def check_alias(alias: str, *, short_allowed: bool) -> str:
    """The custom code as typed (case kept: "Diwali26"), or an AppError saying what's wrong."""
    alias = alias.strip()
    if len(alias) > ALIAS_MAX or not ALIAS_SHAPE.fullmatch(alias):
        raise AppError(400, "ALIAS_INVALID",
                       f"Use letters, numbers and hyphens (not at the start or end), up to {ALIAS_MAX} characters.")
    if alias.lower() in RESERVED:
        raise AppError(400, "ALIAS_RESERVED", f"'{alias}' is reserved by Snip. Pick another.")
    if len(alias) < ALIAS_MIN and not short_allowed:
        raise AppError(403, "SHORT_ALIAS_COORDINATOR_ONLY",
                       f"Custom aliases need at least {ALIAS_MIN} characters. Shorter ones are for coordinators.")
    return alias


def check_destination(url: str) -> str:
    url = url.strip()
    if not url:
        raise AppError(400, "DESTINATION_INVALID", "Enter the address the short link should open.")
    if len(url) > DESTINATION_MAX:
        raise AppError(400, "DESTINATION_INVALID", f"That address is too long (at most {DESTINATION_MAX} characters).")
    if any(ch.isspace() or not ch.isprintable() for ch in url):
        raise AppError(400, "DESTINATION_INVALID", "The address can't contain spaces or control characters.")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 — raises ValueError for a port like :99999
    except ValueError:
        raise AppError(400, "DESTINATION_INVALID", "That isn't a valid web address.") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise AppError(400, "DESTINATION_INVALID", "Only http:// and https:// addresses can be shortened.")
    if not host:
        raise AppError(400, "DESTINATION_INVALID", "The address needs a site, like https://example.com/page.")
    if parts.username is not None or parts.password is not None:
        # https://bank.com@evil.example looks like bank.com but opens evil.example
        raise AppError(400, "DESTINATION_INVALID", "Addresses with a user name or password (user@site) aren't allowed.")
    if host == urlsplit(config.SHORT_LINK_BASE_URL).hostname:
        raise AppError(400, "DESTINATION_INVALID", "A short link can't point to another Snip short link.")
    return url


def clean_tags(tags: list[str]) -> list[str]:
    cleaned: list[str] = []
    for tag in tags:
        tag = "-".join(tag.strip().lower().split())  # "Social Media" → "social-media"
        if not tag:
            continue
        if len(tag) > TAG_MAX or not TAG_SHAPE.fullmatch(tag):
            raise AppError(400, "TAG_INVALID", f"Tags are lower-case letters, numbers and hyphens, up to {TAG_MAX} characters.")
        if tag not in cleaned:
            cleaned.append(tag)
    if len(cleaned) > TAGS_MAX:
        raise AppError(400, "TAG_INVALID", f"A link can have at most {TAGS_MAX} tags.")
    return cleaned


def clean_title(title: str | None) -> str | None:
    title = " ".join((title or "").split())
    if len(title) > TITLE_MAX:
        raise AppError(400, "TITLE_INVALID", f"The title can be at most {TITLE_MAX} characters.")
    return title or None


def short_url(code: str) -> str:
    return f"{config.SHORT_LINK_BASE_URL}/{code}"


def link_label(code: str, title: str | None) -> str:
    """How a notice names a link: "Diwali sale (/diwali2026)", or "/diwali2026" without a title."""
    return f"{title} (/{code})" if title else f"/{code}"
