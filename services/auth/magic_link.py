"""Makes and checks the secret token inside emailed links. Used for two things:

    purpose="invite" → the link that activates a new account   (the admin picks 24 hours, 48 hours or 7 days)
    purpose="reset"  → an admin's "choose a new password" link (valid RESET_LINK_MINUTES = 30)

The token is 32 random bytes (43 URL-safe characters), so it can't be guessed. Only its
SHA-256 hash is stored: someone who copies the database can't turn the hash back into a
working link. (Plain SHA-256 is enough here; bcrypt is for short, guessable passwords.)

A link's life (one row per person per purpose; a new link replaces the row):
    valid    → used     (used_at: it works once)
             → revoked  (revoked_at: the admin pressed Revoke)
             → expired  (past expires_at)
Rows are kept after they stop working, so the page a link opens can say which of these happened
and what to do (PRD FR-I6), and the admin's Users page can show "Invite revoked" or "Invite expired".
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import MagicLink, User
from database.tenant import person_by
from middleware.errors import AppError
from services.messaging.delayed import remind_invite_ending

Purpose = Literal["invite", "reset"]
LinkState = Literal["valid", "used", "revoked", "expired"]

INVITE_HOURS_CHOICES = (24, 48, 168)  # the invite form's "Link expires after": 24 h, 48 h, 7 days
MAX_RESENDS_PER_DAY = 5  # PRD FR-I3
COOLDOWN_SECONDS = {"invite": config.INVITE_RESEND_SECONDS, "reset": config.RESET_RESEND_SECONDS}
NAME = {"invite": "INVITE", "reset": "RESET"}  # error names, e.g. INVITE_LINK_EXPIRED


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hours_text(hours: int) -> str:
    """48 → '48 hours', 168 → '7 days'."""
    return f"{hours // 24} days" if hours % 24 == 0 and hours > 48 else f"{hours} hours"


def lifetime_hours(link: MagicLink) -> int:
    """How long this link was made to last, in whole hours (an invite's 24, 48 or 168)."""
    return max(1, round((link.expires_at - link.created_at).total_seconds() / 3600))


def link_url(purpose: Purpose, token: str) -> str:
    """The address put in the email."""
    path = "/auth/activate" if purpose == "invite" else "/auth/reset-password"
    return f"{config.APP_BASE_URL}{path}?token={token}"


def link_state(link: MagicLink, now: datetime | None = None) -> LinkState:
    if link.used_at is not None:
        return "used"
    if link.revoked_at is not None:
        return "revoked"
    if (now or _now()) >= link.expires_at:
        return "expired"
    return "valid"


async def get_link(db: AsyncSession, user: User, purpose: Purpose) -> MagicLink | None:
    """This person's newest link for this purpose (in any state), or None."""
    return await db.scalar(select(MagicLink).where(MagicLink.user_id == user.id, MagicLink.purpose == purpose))


async def seconds_until_resend(db: AsyncSession, user: User, purpose: Purpose) -> int:
    """0 if a new link may be emailed now, otherwise how many seconds to wait (a short cooldown)."""
    old = await get_link(db, user, purpose)
    if old is None:
        return 0
    waited = (_now() - old.created_at).total_seconds()
    return 0 if waited >= COOLDOWN_SECONDS[purpose] else int(COOLDOWN_SECONDS[purpose] - waited) + 1


async def create_link(
    db: AsyncSession,
    user: User,
    purpose: Purpose,
    *,
    hours: int | None = None,
    sent_by: User | None = None,
    note: str | None = None,
    resends: int = 0,
    resends_since: datetime | None = None,
) -> str:
    """Makes a new link for this user and purpose (the old one stops working) and returns the
    token. Not committed: the route commits only after the email is sent."""
    old = await get_link(db, user, purpose)
    if old:
        await db.delete(old)
        await db.flush()  # delete first, so the UNIQUE (user_id, purpose) rule isn't broken

    lifetime = timedelta(hours=hours or config.INVITE_LINK_HOURS) if purpose == "invite" else timedelta(minutes=config.RESET_LINK_MINUTES)
    token = secrets.token_urlsafe(32)
    now = _now()
    link = MagicLink(
        user_id=user.id, purpose=purpose, token_hash=_hash(token), created_at=now, expires_at=now + lifetime,
        sent_by=sent_by.id if sent_by else None, note=note or None, resends=resends, resends_since=resends_since,
    )
    db.add(link)
    await db.flush()
    if purpose == "invite":
        # FR-DJ3: a reminder for the Admin 6 hours before it ends, saved in the outbox with the invite (both
        # commit, or neither). If the invite is resent, revoked or accepted, the reminder finds that and does nothing.
        await remind_invite_ending(db, link, user.company_id, user.full_name)
    return token


# What the page says for each way a link can stop working (PRD FR-I6).
WHY = {
    ("invite", "used"): "This invite link was already used. Your account is active: sign in with your work email.",
    ("invite", "revoked"): "Your admin cancelled this invite. Ask them to invite you again.",
    ("invite", "expired"): "This invite link has expired. Ask your admin to resend it: the new link replaces this one.",
    ("reset", "used"): "This reset link was already used. If you still can't sign in, ask your admin for a new one.",
    ("reset", "revoked"): "This reset link was cancelled. Ask your admin for a new one.",
    ("reset", "expired"): "This reset link has expired (they last 30 minutes). Ask your admin for a new one.",
}


async def find_valid_link(db: AsyncSession, token: str, purpose: Purpose) -> MagicLink:
    """Returns the stored link for this token if it can still be used. Otherwise raises:
        400 <P>_LINK_INVALID   no such link (made up, or replaced by a newer one)
        410 <P>_LINK_USED / _REVOKED / _EXPIRED
        410 ACCOUNT_DISABLED   the person was disabled since the link was sent
    """
    await person_by(db, "link", _hash(token))  # act as the link's owner (row-level security)
    link = await db.scalar(select(MagicLink).where(MagicLink.token_hash == _hash(token), MagicLink.purpose == purpose))
    if link is None:
        raise AppError(400, f"{NAME[purpose]}_LINK_INVALID",
                       "This link isn't valid. It may have been replaced by a newer one: check for a later email.")
    state = link_state(link)
    if state != "valid":
        raise AppError(410, f"{NAME[purpose]}_LINK_{state.upper()}", WHY[(purpose, state)])
    if link.user.disabled_at is not None:
        raise AppError(410, "ACCOUNT_DISABLED", "This account has been disabled. Ask your company admin.")
    return link


def time_left_text(link: MagicLink) -> str:
    """'14 minutes' or '47 hours', shown on the page the link opens."""
    seconds = (link.expires_at - _now()).total_seconds()
    if seconds >= 2 * 3600:
        return f"{int(seconds // 3600)} hours"
    return f"{max(1, int(seconds // 60))} minutes"
