"""Input rules shared by several routes (Pydantic validators = Python's version of Zod)."""

import re
from urllib.parse import urlsplit


def check_password_strength(pw: str) -> str:
    """Used when activating an account and when resetting a password."""
    if not 8 <= len(pw) <= 64:
        raise ValueError("must be 8 to 64 characters")
    if not re.search(r"[A-Z]", pw):
        raise ValueError("needs at least one uppercase letter")
    if not re.search(r"[a-z]", pw):
        raise ValueError("needs at least one lowercase letter")
    if not re.search(r"[0-9]", pw):
        raise ValueError("needs at least one number")
    if not re.search(r"[^A-Za-z0-9]", pw):
        raise ValueError("needs at least one special character")
    return pw


def check_username(username: str) -> str:
    """3-30 characters: lowercase letters, numbers, dot, underscore. Stored in lowercase."""
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9._]{3,30}", username):
        raise ValueError("must be 3-30 characters: letters, numbers, '.' or '_'")
    return username


def check_full_name(full_name: str) -> str:
    """The person's real name, used for the greeting and the company email initials."""
    full_name = " ".join(full_name.split())  # trim and collapse spaces
    if not 2 <= len(full_name) <= 100 or not re.search(r"[A-Za-z]", full_name):
        raise ValueError("must be 2-100 characters and contain letters")
    return full_name


def check_domain(domain: str) -> str:
    """Like oracle.com or mail.acme.co.uk. Stored in lowercase."""
    domain = domain.strip().lower()
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain) or len(domain) > 120:
        raise ValueError("must look like oracle.com")
    return domain


def mask_email(email: str) -> str:
    """riya@gmail.com → r***@gmail.com, so replies don't show the full address."""
    name, domain = email.split("@", 1)
    return f"{name[0]}***@{domain}"


def check_project_name(name: str) -> str:
    """A Snip Cloud project's name, shown to people on the consent screen ("XYZ wants…")."""
    name = " ".join(name.split())
    if not 2 <= len(name) <= 100:
        raise ValueError("must be 2-100 characters")
    return name


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def check_redirect_uri(uri: str) -> str:
    """An address Snip may send the browser (and a one-time code) back to.

    https://xyz.com/login/snip     ok
    http://localhost:3002/...      ok: plain http only for your own computer
    http://xyz.com/...             no: the code would travel unencrypted
    https://xyz.com/cb#part        no: fragments aren't allowed (RFC 6749)
    https://me@xyz.com/...         no: user info hides where it really goes
    Stored exactly as written: sign-in must name the very same address.
    """
    uri = uri.strip()
    if len(uri) > 500:
        raise ValueError("must be at most 500 characters")
    try:
        parts = urlsplit(uri)
        host = parts.hostname
    except ValueError as exc:
        raise ValueError("isn't a valid address") from exc
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("must be a full address starting with https://")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise ValueError("must use https:// (plain http is only allowed for localhost)")
    if parts.fragment or "#" in uri:
        raise ValueError("can't contain a # part")
    if "@" in parts.netloc:
        raise ValueError("can't contain a user name or password")
    return uri
