"""Makes and checks the secret token inside emailed links. Used for two things:

    purpose="invite" → the link that activates a new account   (valid INVITE_LINK_HOURS)
    purpose="reset"  → the "forgot password" link              (valid RESET_LINK_MINUTES)

The token is 32 random bytes (43 URL-safe characters), so it can't be guessed. Only its
SHA-256 hash is stored: someone who copies the database can't turn the hash back into a
working link. (Plain SHA-256 is enough here; bcrypt is for short, guessable passwords.)
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import MagicLink, User
from middleware.errors import AppError

Purpose = Literal["invite", "reset"]

# How long each kind of link lives, and how long to wait between emails.
LIFETIME = {
    "invite": timedelta(hours=config.INVITE_LINK_HOURS),
    "reset": timedelta(minutes=config.RESET_LINK_MINUTES),
}
COOLDOWN_SECONDS = {"invite": config.INVITE_RESEND_SECONDS, "reset": config.RESET_RESEND_SECONDS}
LIFETIME_TEXT = {"invite": f"{config.INVITE_LINK_HOURS} hours", "reset": f"{config.RESET_LINK_MINUTES} minutes"}

# The error names, e.g. INVITE_LINK_INVALID or RESET_LINK_EXPIRED.
NAME = {"invite": "INVITE", "reset": "RESET"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def link_url(purpose: Purpose, token: str) -> str:
    """The address put in the email."""
    path = "/auth/activate" if purpose == "invite" else "/auth/reset-password"
    return f"{config.APP_BASE_URL}{path}?token={token}"


async def get_open_link(db: AsyncSession, user: User, purpose: Purpose) -> MagicLink | None:
    return await db.scalar(select(MagicLink).where(MagicLink.user_id == user.id, MagicLink.purpose == purpose))


async def seconds_until_resend(db: AsyncSession, user: User, purpose: Purpose) -> int:
    """0 if a new link may be emailed now, otherwise how many seconds to wait."""
    old = await get_open_link(db, user, purpose)
    if old is None:
        return 0
    waited = (_now() - old.created_at).total_seconds()
    if waited >= COOLDOWN_SECONDS[purpose]:
        return 0
    return int(COOLDOWN_SECONDS[purpose] - waited) + 1


async def create_link(db: AsyncSession, user: User, purpose: Purpose) -> str:
    """Makes a new link for this user and purpose (the old one stops working) and returns
    the token. Not committed: the route commits only after the email is sent."""
    old = await get_open_link(db, user, purpose)
    if old:
        await db.delete(old)
        await db.flush()  # delete first, so the UNIQUE (user_id, purpose) rule isn't broken

    token = secrets.token_urlsafe(32)
    now = _now()
    db.add(
        MagicLink(
            user_id=user.id,
            purpose=purpose,
            token_hash=_hash(token),
            created_at=now,
            expires_at=now + LIFETIME[purpose],
        )
    )
    await db.flush()
    return token


async def find_valid_link(db: AsyncSession, token: str, purpose: Purpose) -> MagicLink:
    """Returns the stored link for this token, or raises <PURPOSE>_LINK_INVALID / _EXPIRED."""
    link = await db.scalar(
        select(MagicLink).where(MagicLink.token_hash == _hash(token), MagicLink.purpose == purpose)
    )
    if link is None:
        raise AppError(
            400, f"{NAME[purpose]}_LINK_INVALID", "This link is not valid or was already used. Ask for a new one."
        )
    if _now() > link.expires_at:
        await db.delete(link)
        await db.commit()
        raise AppError(
            400, f"{NAME[purpose]}_LINK_EXPIRED", f"This link is older than {LIFETIME_TEXT[purpose]}. Ask for a new one."
        )
    return link


def time_left_text(link: MagicLink) -> str:
    """'14 minutes' or '47 hours', shown on the page the link opens."""
    seconds = (link.expires_at - _now()).total_seconds()
    if seconds >= 2 * 3600:
        return f"{int(seconds // 3600)} hours"
    return f"{max(1, int(seconds // 60))} minutes"
