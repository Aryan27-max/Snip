"""The Snip session cookie: "this browser is signed in to Snip" for Login with Snip.

When someone signs in on the authorize page (password + emailed code), Snip sets:

    snip_session = a small JWT signed with JWT_SECRET: {aud: "snip:session", sub: user id, exp}

    HttpOnly    page JavaScript can't read it
    SameSite    "lax": other sites can't send it with background requests (fetch/POST), so
                they can't make your browser approve an app for you
    Secure      https only, when APP_BASE_URL is https (ngrok). Plain http://localhost is allowed
    Path /      the whole Snip site (the browser reaches the API through /api)
    lifetime    OAUTH_SESSION_MINUTES

While it's valid, every app's "Login with Snip" skips the password and the code.
It's separate from Snip's own Bearer token: different "aud", so neither is accepted as the other.
The user is looked up on every use, so a deactivated account stops working at once.
"""

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Response
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import User
from middleware.logs import get_logger

log = get_logger("services.snip_session")

COOKIE_NAME = "snip_session"
AUDIENCE = "snip:session"


def _cookie_options() -> dict:
    return {"httponly": True, "secure": config.APP_BASE_URL.startswith("https://"), "samesite": "lax", "path": "/"}


def set_session_cookie(response: Response, user: User) -> None:
    expires = datetime.now(timezone.utc) + timedelta(minutes=config.OAUTH_SESSION_MINUTES)
    token = jwt.encode({"aud": AUDIENCE, "sub": str(user.id), "exp": expires}, config.JWT_SECRET, algorithm="HS256")
    response.set_cookie(COOKIE_NAME, token, max_age=config.OAUTH_SESSION_MINUTES * 60, **_cookie_options())


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, **_cookie_options())


async def session_user(db: AsyncSession, cookie: str | None) -> User | None:
    """The signed-in user, or None: no cookie, expired, forged, or the account is gone or inactive."""
    if not cookie:
        return None
    try:
        data = jwt.decode(cookie, config.JWT_SECRET, algorithms=["HS256"], audience=AUDIENCE, options={"require": ["sub", "exp"]})
        user_id = int(data["sub"])
    except jwt.ExpiredSignatureError:
        return None  # normal: the session simply ran out
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError) as exc:
        log.warning("Rejected a snip_session cookie: %s", exc.__class__.__name__)
        return None
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user
