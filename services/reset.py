"""Makes and checks the secret token inside a "forgot password" magic link.

The token is 32 random bytes (43 URL-safe characters), so it can't be guessed. Only its
SHA-256 hash is stored: someone who copies the database can't turn the hash back into a
working link. (Plain SHA-256 is enough here; bcrypt is for short, guessable passwords.)
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import PasswordResetToken, User
from middleware.errors import AppError


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_reset_token(db: AsyncSession, user: User) -> str | None:
    """Returns a new token for the link (replacing any old one), or None if a link was
    sent less than RESET_RESEND_SECONDS ago. Not committed: the route commits after the email is sent."""
    old = await db.scalar(select(PasswordResetToken).where(PasswordResetToken.user_id == user.id))
    if old:
        if (_now() - old.created_at).total_seconds() < config.RESET_RESEND_SECONDS:
            return None
        await db.delete(old)  # the old link stops working
        await db.flush()

    token = secrets.token_urlsafe(32)
    now = _now()
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=_hash(token),
            created_at=now,
            expires_at=now + timedelta(minutes=config.RESET_LINK_MINUTES),
        )
    )
    await db.flush()
    return token


async def find_valid_token(db: AsyncSession, token: str) -> PasswordResetToken:
    """Returns the stored row for this token, or raises RESET_LINK_INVALID / RESET_LINK_EXPIRED."""
    row = await db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == _hash(token)))
    if row is None:
        raise AppError(400, "RESET_LINK_INVALID", "This reset link is not valid or was already used. Ask for a new one.")
    if _now() > row.expires_at:
        await db.delete(row)
        await db.commit()
        raise AppError(
            400, "RESET_LINK_EXPIRED", f"This reset link is older than {config.RESET_LINK_MINUTES} minutes. Ask for a new one."
        )
    return row


def minutes_left(row: PasswordResetToken) -> int:
    return max(1, int((row.expires_at - _now()).total_seconds() // 60))
