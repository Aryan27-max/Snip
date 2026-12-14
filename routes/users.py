"""Route: the admin's list of everyone in their company, with a status for each person.

    active   → activated, can log in
    waiting  → invited, the activation link is still valid
    expired  → invited, but the link ran out (the admin should resend it)

The admin console's Users page is built from this list.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from database.db import get_db
from database.models import MagicLink, User
from middleware.auth import require_roles
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger

router = APIRouter(tags=["users"])
log = get_logger("routes.users")


@router.get("/users")
async def list_users(admin: User = Depends(require_roles("admin")), db: AsyncSession = Depends(get_db)):
    try:
        inviter = aliased(User)  # the same users table again, to read the inviter's name
        rows = (
            await db.execute(
                select(User, MagicLink.expires_at, inviter.full_name)
                .outerjoin(MagicLink, (MagicLink.user_id == User.id) & (MagicLink.purpose == "invite"))
                .outerjoin(inviter, inviter.id == User.invited_by)
                .where(User.company_id == admin.company_id)  # only the admin's own tenant
                .order_by(User.id)
            )
        ).all()

        now = datetime.now(timezone.utc)
        users = []
        for user, link_expires_at, invited_by_name in rows:
            if user.is_active:
                status = "active"
            elif link_expires_at and link_expires_at > now:
                status = "waiting"
            else:
                status = "expired"
            users.append(
                {
                    "id": user.id,
                    "full_name": user.full_name,
                    "username": user.username,
                    "personal_email": user.personal_email,
                    "company_email": user.company_email,
                    "role": user.role.name,
                    "status": status,
                    "is_you": user.id == admin.id,
                    "invited_by": invited_by_name,
                    "created_at": user.created_at.isoformat() if user.created_at else None,
                    "activated_at": user.activated_at.isoformat() if user.activated_at else None,
                    "link_expires_at": link_expires_at.isoformat() if link_expires_at and status == "waiting" else None,
                }
            )
        return {"users": users}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "listing your company's users", exc) from exc
