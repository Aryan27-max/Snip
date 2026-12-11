"""Makes and checks the 6-digit login code.

The code is stored as an HMAC-SHA256 hash (keyed with JWT_SECRET), never as plain digits.
bcrypt isn't needed here: the code only lives 5 minutes and allows 5 guesses, and the
secret key means a stolen database alone isn't enough to work the codes out.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import LoginOtp, User
from middleware.errors import AppError


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(code: str) -> str:
    return hmac.new(config.JWT_SECRET.encode(), code.encode(), hashlib.sha256).hexdigest()


async def get_pending_otp(db: AsyncSession, user: User) -> LoginOtp | None:
    return await db.scalar(select(LoginOtp).where(LoginOtp.user_id == user.id))


async def create_otp(db: AsyncSession, user: User) -> str:
    """Makes a new code for this user (replacing any old one) and returns the plain code
    so it can be emailed. Not committed: the route commits only after the email is sent."""
    old = await get_pending_otp(db, user)
    if old:
        waited = (_now() - old.created_at).total_seconds()
        if waited < config.OTP_RESEND_SECONDS:
            wait = int(config.OTP_RESEND_SECONDS - waited) + 1
            raise AppError(429, "OTP_RESEND_TOO_SOON", f"A code was just sent. Wait {wait} seconds before asking again.")
        await db.delete(old)  # the old code stops working
        await db.flush()

    code = f"{secrets.randbelow(1_000_000):06d}"  # 000000-999999, cryptographically random
    now = _now()
    db.add(
        LoginOtp(
            user_id=user.id,
            code_hash=_hash(code),
            attempts=0,
            created_at=now,
            expires_at=now + timedelta(minutes=config.OTP_MINUTES),
        )
    )
    await db.flush()
    return code


async def verify_otp(db: AsyncSession, user: User, code: str) -> None:
    """Returns quietly if the code is right (and deletes it, so it works once).
    Otherwise raises an AppError. Failed attempts are committed right away so they count."""
    otp = await get_pending_otp(db, user)
    if otp is None:
        raise AppError(400, "OTP_NOT_REQUESTED", "No login code is waiting. Log in with your email and password first.")

    if _now() > otp.expires_at:
        await db.delete(otp)
        await db.commit()
        raise AppError(401, "OTP_EXPIRED", f"This code is older than {config.OTP_MINUTES} minutes. Log in again for a new one.")

    if not hmac.compare_digest(otp.code_hash, _hash(code)):  # compare_digest: constant-time comparison
        otp.attempts += 1
        attempts_left = config.OTP_MAX_ATTEMPTS - otp.attempts
        if attempts_left <= 0:
            await db.delete(otp)
            await db.commit()
            raise AppError(429, "OTP_TOO_MANY_ATTEMPTS", "Too many wrong codes. Log in again to get a new one.")
        await db.commit()
        raise AppError(401, "OTP_INVALID", f"That code is wrong. {attempts_left} attempt{'' if attempts_left == 1 else 's'} left.")

    await db.delete(otp)  # correct: use it up
