"""Sessions: how Snip remembers that a browser is signed in.

After a successful sign-in, Snip makes a random secret (32 bytes) and:

    sessions table   keeps only SHA-256(secret), who it belongs to, how they signed in, and when it ends
    snip_session     an httpOnly cookie holding the secret itself
    snip_csrf        a readable cookie holding HMAC(JWT_SECRET, secret)  (see "CSRF" below)

On every request the cookie's secret is hashed and looked up. Nothing in the cookie is trusted
on its own, so signing out (deleting the row) works at once, everywhere.

Cookie settings
    HttpOnly    page JavaScript can't read snip_session, so a script injected into a page can't steal it
    SameSite    Lax: other sites' background requests (fetch, form POST) don't carry it
    Secure      https only, when APP_BASE_URL is https (ngrok). Plain http://localhost is allowed
    Path /      the whole site: the browser reaches the API through /api

When a session ends
    SESSION_HOURS after sign-in (it can't be stretched beyond that)
    SESSION_IDLE_MINUTES after the last request
    sign out (this browser), sign out everywhere, a password change or reset (every browser)
    the account is deactivated (checked on every request)

CSRF (cross-site request forgery)
    SameSite=Lax already stops other sites' POSTs from carrying the cookie. As a second lock, every
    request that changes something (POST, PUT, PATCH, DELETE) must also send the header
    X-CSRF-Token with the snip_csrf cookie's value. Another site can't read our cookies, so it can't
    copy the value into a header. The value is derived from the session's secret, so it only works
    with the session it was made for, and it needs no extra column.

The same session is used by Snip's own pages AND by the "Login with Snip" authorize page:
sign in once, and apps that use Login with Snip skip the password too.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import Session, User
from database.tenant import find_owner, person_by, use_context
from middleware.logs import get_logger

log = get_logger("services.auth.sessions")

COOKIE_NAME = "snip_session"
CSRF_COOKIE_NAME = "snip_csrf"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
TOUCH_EVERY = timedelta(seconds=60)  # how often last_seen_at is written (not on every single request)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def csrf_value(secret: str) -> str:
    return hmac.new(config.JWT_SECRET.encode(), f"csrf:{secret}".encode(), hashlib.sha256).hexdigest()


def _cookie_options() -> dict:
    return {"secure": config.APP_BASE_URL.startswith("https://"), "samesite": "lax", "path": "/"}


# ---------- Starting and ending ----------


async def start_session(db: AsyncSession, response: Response, request: Request, user: User, signed_in_with: str) -> Session:
    """Saves a new session row and puts its cookies on the response. Commits."""
    secret = secrets.token_urlsafe(32)
    row = Session(
        user_id=user.id,
        token_hash=_hash(secret),
        signed_in_with=signed_in_with,
        user_agent=(request.headers.get("user-agent") or "")[:200] or None,
        created_at=_now(),
        last_seen_at=_now(),
        expires_at=_now() + timedelta(hours=config.SESSION_HOURS),
    )
    db.add(row)
    user.last_sign_in_at = row.created_at  # shown as "Last sign-in" on the admin's Users page
    await db.commit()

    max_age = config.SESSION_HOURS * 3600
    response.set_cookie(COOKIE_NAME, secret, max_age=max_age, httponly=True, **_cookie_options())
    response.set_cookie(CSRF_COOKIE_NAME, csrf_value(secret), max_age=max_age, httponly=False, **_cookie_options())
    log.info("Session %s started for user %s (%s)", row.id, user.id, signed_in_with)
    return row


def clear_cookies(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, httponly=True, **_cookie_options())
    response.delete_cookie(CSRF_COOKIE_NAME, **_cookie_options())


async def end_session(db: AsyncSession, secret: str | None) -> None:
    """Sign out this browser. Not committed."""
    if secret:
        company_id, user_id = await find_owner(db, "session", _hash(secret))
        if user_id is None:
            return
        await use_context(db, company_id, user_id)  # it's their own session row
        await db.execute(delete(Session).where(Session.token_hash == _hash(secret)))


async def end_all_sessions(db: AsyncSession, user_id: int, keep_secret: str | None = None) -> None:
    """Sign out every browser of this person (optionally all but the current one). Not committed."""
    query = delete(Session).where(Session.user_id == user_id)
    if keep_secret:
        query = query.where(Session.token_hash != _hash(keep_secret))
    await db.execute(query)


# ---------- Checking ----------


def is_over(row: Session, now: datetime | None = None) -> bool:
    now = now or _now()
    return now >= row.expires_at or now - row.last_seen_at >= timedelta(minutes=config.SESSION_IDLE_MINUTES)


async def find_session(db: AsyncSession, secret: str | None) -> Session | None:
    """The live session for this cookie, or None (no cookie, unknown, ended, or the person is inactive).
    An ended session's row is deleted. last_seen_at is moved forward at most once a minute."""
    if not secret:
        return None
    # Whose session is it? From here on, the request acts as that person (row-level security).
    if await person_by(db, "session", _hash(secret)) is None:
        return None
    row = await db.scalar(select(Session).where(Session.token_hash == _hash(secret)))
    if row is None:
        return None
    now = _now()
    if is_over(row, now) or not row.user.is_active:
        await db.delete(row)
        await db.commit()
        return None
    if now - row.last_seen_at >= TOUCH_EVERY:
        row.last_seen_at = now
        await db.commit()
    return row


def csrf_ok(request: Request, secret: str) -> bool:
    """Safe methods need nothing. Others need X-CSRF-Token = the value made for this session."""
    if request.method in SAFE_METHODS:
        return True
    sent = request.headers.get(CSRF_HEADER, "")
    return hmac.compare_digest(sent, csrf_value(secret))


def session_info(row: Session) -> dict:
    """What the frontend may know about its session (no secrets)."""
    return {
        "signed_in_with": row.signed_in_with,
        "expires_at": row.expires_at.isoformat(),
        "idle_minutes": config.SESSION_IDLE_MINUTES,
    }
