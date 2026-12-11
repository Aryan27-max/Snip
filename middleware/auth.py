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
from middleware.errors import AppError

# ---------- Passwords ----------
# Step 1: SHA-256 the password (bcrypt only reads 72 bytes, this makes any length fit).
# Step 2: bcrypt it. bcrypt makes its own random salt and keeps it inside the hash.
# bcrypt is slow on purpose, so it runs in a thread (asyncio.to_thread) to not freeze the server.


def _sha256(password: str) -> bytes:
    return base64.b64encode(hashlib.sha256(password.encode()).digest())


async def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=config.BCRYPT_ROUNDS)
    hashed = await asyncio.to_thread(bcrypt.hashpw, _sha256(password), salt)
    return hashed.decode()


async def check_password(password: str, password_hash: str) -> bool:
    return await asyncio.to_thread(bcrypt.checkpw, _sha256(password), password_hash.encode())


# ---------- Tokens (JWT) ----------


def create_token(user: User) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=config.TOKEN_MINUTES)
    payload = {"sub": str(user.id), "role": user.role.name, "company_id": user.company_id, "exp": expires}
    return jwt.encode(payload, config.JWT_SECRET, algorithm="HS256")


# ---------- The middleware ----------
# A route that needs login adds:   user: User = Depends(get_current_user)
# A route that needs a role adds:  user: User = Depends(require_roles("admin"))


async def get_current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> User:
    if not authorization or not authorization.startswith("Bearer "):
        raise AppError(401, "TOKEN_MISSING", "Send the header 'Authorization: Bearer <token>'.")
    token = authorization.removeprefix("Bearer ")

    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise AppError(401, "TOKEN_EXPIRED", "Your 2-minute session is over. Please log in again.")
    except jwt.InvalidTokenError:
        raise AppError(401, "TOKEN_INVALID", "This token is not valid.")

    user = await db.get(User, int(payload["sub"]))
    if user is None:
        raise AppError(401, "USER_NOT_FOUND", "The user in this token no longer exists.")
    return user


def require_roles(*allowed: str):
    async def check(user: User = Depends(get_current_user)) -> User:
        if user.role.name not in allowed:
            raise AppError(
                403, "FORBIDDEN_ROLE", f"Role '{user.role.name}' can't access this. Allowed: {', '.join(allowed)}."
            )
        return user

    return check
