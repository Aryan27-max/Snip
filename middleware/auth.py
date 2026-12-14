"""Everything about passwords, tokens and roles."""

import asyncio
import base64
import hashlib
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import User
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger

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


# ---------- Tokens (JWT) ----------


def create_token(user: User) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=config.TOKEN_MINUTES)
    payload = {
        "sub": str(user.id),  # who
        "role": user.role.name,  # what they may do
        "tenant_id": str(user.company.tenant_id),  # which company (tenant) they belong to
        "exp": expires,  # when the token stops working
    }
    try:
        return jwt.encode(payload, config.JWT_SECRET, algorithm="HS256")
    except Exception as exc:  # e.g. JWT_SECRET missing from .env
        log.exception("Making a JWT failed for user %s", user.id, exc_info=exc)
        raise AppError(500, "TOKEN_NOT_CREATED", "We couldn't sign you in. Please try again.") from exc


# ---------- The middleware ----------
# A route that needs login adds:   user: User = Depends(get_current_user)
# A route that needs a role adds:  user: User = Depends(require_roles("admin"))


async def get_current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> User:
    # 1. The header: "Bearer <token>" ("bearer" in any case, extra spaces allowed).
    scheme, _, token = (authorization or "").strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise AppError(401, "TOKEN_MISSING", "Send the header 'Authorization: Bearer <token>'.")

    # 2. The token: our signature, not expired, and it must say who (sub) and which company (tenant_id).
    try:
        payload = jwt.decode(
            token, config.JWT_SECRET, algorithms=["HS256"],
            options={"require": ["sub", "exp"]},
        )
        user_id = int(payload["sub"])  # "abc" or a missing sub would crash later; catch it here
    except jwt.ExpiredSignatureError:
        raise AppError(401, "TOKEN_EXPIRED", f"Your {config.TOKEN_MINUTES}-minute session is over. Please log in again.")
    except jwt.InvalidAudienceError:
        # e.g. the Google sign-in cookie (aud "snip:google-login") sent as a Bearer token
        log.warning("A token with an audience was used as a login token")
        raise AppError(401, "TOKEN_INVALID", "This token is not valid.")
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError) as exc:
        log.info("Rejected a token: %s", exc.__class__.__name__)
        raise AppError(401, "TOKEN_INVALID", "This token is not valid.")

    # 3. The user must still exist, be active, and still be in the token's company.
    try:
        user = await db.get(User, user_id)
    except Exception as exc:
        raise await unexpected(db, "checking your token", exc) from exc
    if user is None:
        raise AppError(401, "USER_NOT_FOUND", "The user in this token no longer exists.")
    if not user.is_active:
        raise AppError(403, "ACCOUNT_NOT_ACTIVE", "This account is not active.")
    # The token's tenant must still be the user's company (tokens from before v3 have no tenant_id).
    if payload.get("tenant_id") != str(user.company.tenant_id):
        raise AppError(401, "TOKEN_INVALID", "This token is not valid.")
    return user


def require_roles(*allowed: str):
    async def check(user: User = Depends(get_current_user)) -> User:
        if user.role.name not in allowed:
            log.info("User %s (%s) refused: needs %s", user.id, user.role.name, "/".join(allowed))
            raise AppError(
                403, "FORBIDDEN_ROLE", f"Role '{user.role.name}' can't access this. Allowed: {', '.join(allowed)}."
            )
        return user

    return check
