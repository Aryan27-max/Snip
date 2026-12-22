"""Makes and checks the emailed 6-digit codes.

Every code has a purpose, and only works for that purpose:
    signup        confirm a new company's first admin            (routes/auth/signup.py)
    signin        sign in with just a code (not for admins)      (routes/auth/auth.py)
    second_step   an admin's code after a correct password       (routes/auth/auth.py)
    google_step   an admin's code after Google sign-in           (routes/auth/google_auth.py)
    reset         forgot password                                (routes/auth/password.py)

A code lives OTP_MINUTES (10), allows OTP_MAX_ATTEMPTS (5) wrong guesses, and works once.
It's stored as an HMAC-SHA256 hash (keyed with JWT_SECRET), never as plain digits.
bcrypt isn't needed here: with minutes to live and 5 guesses, the code can't be brute-forced,
and the secret key means a stolen database alone isn't enough to work codes out.

Wrong, expired, used, never-sent, or "no such account": all get the same answer (CODE_INVALID),
so the code box can't be used to find out who has an account.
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
from services.notify.email_worker import code_email_failed

PURPOSES = ("signup", "signin", "second_step", "google_step", "reset")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(code: str) -> str:
    return hmac.new(config.JWT_SECRET.encode(), code.encode(), hashlib.sha256).hexdigest()


def wrong_code() -> AppError:
    return AppError(400, "CODE_INVALID", "That code is wrong or has expired. Check it, or ask for a new one.")


async def get_pending_otp(db: AsyncSession, user: User, purpose: str) -> LoginOtp | None:
    """The live code for this purpose, or None (an expired one counts as none)."""
    otp = await db.scalar(select(LoginOtp).where(LoginOtp.user_id == user.id, LoginOtp.purpose == purpose))
    return otp if otp is not None and _now() < otp.expires_at else None


async def seconds_until_resend(db: AsyncSession, user: User, purpose: str) -> int:
    """0 if a new code may be sent now, otherwise how long to wait."""
    old = await db.scalar(select(LoginOtp).where(LoginOtp.user_id == user.id, LoginOtp.purpose == purpose))
    if old is None:
        return 0
    waited = (_now() - old.created_at).total_seconds()
    return max(0, int(config.OTP_RESEND_SECONDS - waited) + 1) if waited < config.OTP_RESEND_SECONDS else 0


async def create_otp(db: AsyncSession, user: User, purpose: str) -> str:
    """Makes a new code for this user and purpose (replacing the old one) and returns the plain code
    so it can be emailed. Not committed: the route commits only after the email is sent."""
    assert purpose in PURPOSES, purpose
    wait = await seconds_until_resend(db, user, purpose)
    if wait:
        raise AppError(429, "OTP_RESEND_TOO_SOON", f"A code was just sent. Wait {wait} seconds before asking again.")
    old = await db.scalar(select(LoginOtp).where(LoginOtp.user_id == user.id, LoginOtp.purpose == purpose))
    if old is not None:
        await db.delete(old)  # the old code stops working
        await db.flush()

    code = f"{secrets.randbelow(1_000_000):06d}"  # 000000-999999, cryptographically random
    now = _now()
    db.add(LoginOtp(user_id=user.id, purpose=purpose, code_hash=_hash(code), attempts=0,
                    created_at=now, expires_at=now + timedelta(minutes=config.OTP_MINUTES)))
    await db.flush()
    return code


async def use_otp(db: AsyncSession, user: User | None, purpose: str, code: str) -> User:
    """Returns the user if the code is right for this purpose, and deletes the code (it works once).
    Otherwise raises CODE_INVALID (or CODE_LOCKED after too many wrong guesses).
    user=None (no such account) fails exactly like a wrong code. Wrong guesses are committed at once."""
    otp = await get_pending_otp(db, user, purpose) if user is not None else None
    if otp is None:
        raise wrong_code()

    if not hmac.compare_digest(otp.code_hash, _hash(code)):  # compare_digest: constant-time comparison
        otp.attempts += 1
        if otp.attempts >= config.OTP_MAX_ATTEMPTS:
            await db.delete(otp)
            await db.commit()
            raise AppError(429, "CODE_LOCKED", "Too many wrong codes. Ask for a new one.")
        await db.commit()
        if await code_email_failed(db, user.id, otp.created_at):  # the code never reached them (FR-EM6)
            raise AppError(400, "CODE_NOT_DELIVERED", "We couldn't email you the code. Ask for a new one.")
        raise wrong_code()

    await db.delete(otp)  # correct: use it up
    await db.flush()
    return user
