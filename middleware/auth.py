"""Everything about passwords, who is signed in, and roles."""

import asyncio
import base64
import hashlib
import secrets

import bcrypt
from fastapi import Cookie, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import User
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from services.rate_limit import USER, enforce
from services.auth.sessions import COOKIE_NAME, csrf_ok, find_session

log = get_logger("auth")

# ---------- Passwords ----------
# Step 1: SHA-256 the password (bcrypt only reads 72 bytes, this makes any length fit).
# Step 2: bcrypt it. bcrypt makes its own random salt and keeps it inside the hash.
# bcrypt is slow on purpose, so it runs in a thread (asyncio.to_thread) to not freeze the server.


def _sha256(password: str) -> bytes:
    return base64.b64encode(hashlib.sha256(password.encode()).digest())


async def hash_password(password: str) -> str:
    try:
        salt = bcrypt.gensalt(rounds=config.BCRYPT_ROUNDS)
        hashed = await asyncio.to_thread(bcrypt.hashpw, _sha256(password), salt)
        return hashed.decode()
    except Exception as exc:  # e.g. BCRYPT_ROUNDS outside 4-31 in .env
        log.exception("Hashing a password failed (BCRYPT_ROUNDS=%s)", config.BCRYPT_ROUNDS, exc_info=exc)
        raise AppError(500, "PASSWORD_HASH_FAILED", "We couldn't save the password. Please try again.") from exc


async def check_password(password: str, password_hash: str | None) -> bool:
    # No password yet (invited, not activated): nothing can match.
    if not password_hash:
        return False
    try:
        return await asyncio.to_thread(bcrypt.checkpw, _sha256(password), password_hash.encode())
    except ValueError as exc:  # the stored hash is broken ("Invalid salt"): a data problem, not a wrong password
        log.error("Stored password hash is not a valid bcrypt hash: %s", exc)
        raise AppError(500, "PASSWORD_CHECK_FAILED", "We couldn't check the password. Reset it with 'Forgot password'.") from exc


# A bcrypt hash of a random password, made once. Checking a password for an email with no account
# runs against it, so "no such account" takes as long as "wrong password" and timing gives nothing away.
_DECOY_HASH: str | None = None


async def check_password_or_decoy(password: str, password_hash: str | None) -> bool:
    global _DECOY_HASH
    if password_hash:
        return await check_password(password, password_hash)
    if _DECOY_HASH is None:
        _DECOY_HASH = await hash_password(secrets.token_urlsafe(16))
    await check_password(password, _DECOY_HASH)
    return False


# ---------- The middleware ----------
# A route that needs a signed-in person adds:   user: User = Depends(get_current_user)
# A route that needs a role adds:               user: User = Depends(require(Action.X))  (middleware/permissions.py)
#
# It reads the httpOnly snip_session cookie (services/auth/sessions.py), finds the live session, and for
# anything that changes data (POST, PUT, PATCH, DELETE) checks the X-CSRF-Token header too.
# The session row is left on request.state.session for routes that need it (sign out, /auth/me).


async def get_current_user(
    request: Request,
    snip_session: str | None = Cookie(default=None, alias=COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
) -> User:
    if not snip_session:
        raise AppError(401, "SESSION_MISSING", "You're not signed in. Sign in first.")
    try:
        row = await find_session(db, snip_session)
    except Exception as exc:
        raise await unexpected(db, "checking your session", exc) from exc
    if row is None:
        raise AppError(401, "SESSION_ENDED", "Your session ended. Sign in again.")
    if not csrf_ok(request, snip_session):
        log.warning("CSRF check failed for user %s on %s %s", row.user_id, request.method, request.url.path)
        raise AppError(403, "CSRF_FAILED", "This request didn't come from a Snip page. Reload the page and try again.")
    request.state.session = row
    await enforce(request, (USER, str(row.user_id)))  # 429 after 120 requests a minute (fails open)
    return row.user


def require_roles(*allowed: str):
    async def check(user: User = Depends(get_current_user)) -> User:
        if user.role.name not in allowed:
            log.info("User %s (%s) refused: needs %s", user.id, user.role.name, "/".join(allowed))
            raise AppError(
                403, "FORBIDDEN_ROLE", f"Role '{user.role.name}' can't access this. Allowed: {', '.join(allowed)}."
            )
        return user

    return check
