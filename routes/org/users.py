"""Routes: the admin console's Users page (PRD v1.1 FR-I3, FR-I4, FR-I7, FR-I8, FR-A5).

    GET  /users                       everyone in the admin's company, each with a status

Each status allows certain actions (all admin-only, all for people in the admin's own company):

    status           what it means                              actions
    active           can sign in                                Send reset link · Disable · change role
    invite_sent      invited; the link still works              Resend · Revoke
    invite_expired   invited; the link ran out                  Resend · Revoke
    invite_revoked   the admin cancelled the invite             Invite again
    disabled         an admin turned the account off            Enable

    POST /users/{id}/resend          a new link (same expiry and note); the old one dies. At most 5 a day.
    POST /users/{id}/revoke          the link dies at once; status becomes invite_revoked
    POST /users/{id}/invite-again    {expires_hours, note} a fresh invite for a revoked one
    POST /users/{id}/disable         {reason} can't sign in by any path; every session ends at once;
                                     the person (and later their links) stays, for audit
    POST /users/{id}/enable          active again, same role
    POST /users/{id}/role            {role} coordinator / member / viewer (not for admins, not yourself)
    POST /users/{id}/reset-link      a 30-minute link to choose a new password
"""

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

import config
from database.db import get_db
from database.models import LoginOtp, MagicLink, Role, User, WorkspaceMember
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import ADMIN, Action, require
from routes.org.invites import InviteHours, clean_note
from routes.validators import mask_email
from services.messaging import outbox
from services.auth.magic_link import (MAX_RESENDS_PER_DAY, create_link, get_link, hours_text, lifetime_hours, link_state,
                                 link_url, seconds_until_resend)
from services.notify.mailer import send_invite_email, send_reset_email
from services.auth.sessions import end_all_sessions

router = APIRouter(tags=["users"])
log = get_logger("routes.org.users")
admin_only = require(Action.MANAGE_USERS)

Status = Literal["active", "invite_sent", "invite_expired", "invite_revoked", "disabled"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def status_of(user: User, invite: MagicLink | None) -> Status:
    if user.disabled_at is not None:
        return "disabled"
    if user.is_active:
        return "active"
    state = link_state(invite) if invite else "expired"
    return {"valid": "invite_sent", "revoked": "invite_revoked"}.get(state, "invite_expired")


def resends_used(invite: MagicLink | None, now: datetime) -> tuple[int, datetime]:
    """How many resends in the current 24-hour window, and when that window started."""
    if invite and invite.resends_since and now - invite.resends_since < timedelta(hours=24):
        return invite.resends, invite.resends_since
    return 0, now


# ---------- The list ----------


@router.get("/users")
async def list_users(admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        inviter, disabler = aliased(User), aliased(User)  # the users table again, for names
        rows = (await db.execute(
            select(User, MagicLink, inviter.full_name, disabler.full_name)
            .outerjoin(MagicLink, (MagicLink.user_id == User.id) & (MagicLink.purpose == "invite"))
            .outerjoin(inviter, inviter.id == User.invited_by)
            .outerjoin(disabler, disabler.id == User.disabled_by)
            .where(User.company_id == admin.company_id)  # only the admin's own tenant
            .order_by(User.id)
        )).all()

        now = _now()
        iso = lambda value: value.isoformat() if value else None  # noqa: E731
        users = []
        for user, invite, invited_by, disabled_by in rows:
            status = status_of(user, invite)
            waiting = status in ("invite_sent", "invite_expired")
            users.append({
                "id": user.id,
                "full_name": user.full_name,
                "email": user.email,
                "role": user.role.name,
                "status": status,
                "is_you": user.id == admin.id,
                "invited_by": invited_by,
                "created_at": iso(user.created_at),
                "activated_at": iso(user.activated_at),
                "last_sign_in_at": iso(user.last_sign_in_at),
                "link_expires_at": iso(invite.expires_at) if invite and waiting else None,
                "resends_left": MAX_RESENDS_PER_DAY - resends_used(invite, now)[0] if waiting else None,
                "disabled_at": iso(user.disabled_at),
                "disabled_by": disabled_by,
                "disabled_reason": user.disabled_reason,
            })
        return {"users": users}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "listing your company's users", exc) from exc


# ---------- Shared checks ----------


async def person_and_status(db: AsyncSession, admin: User, user_id: int) -> tuple[User, MagicLink | None, Status]:
    person = await db.get(User, user_id)
    if person is None or person.company_id != admin.company_id:  # other companies' people don't exist for you
        raise AppError(404, "USER_NOT_FOUND", "No one with that id in your company.")
    invite = await get_link(db, person, "invite")
    return person, invite, status_of(person, invite)


def need(status: Status, allowed: tuple[Status, ...], action: str) -> None:
    if status not in allowed:
        words = {"active": "active", "invite_sent": "waiting for their invite", "invite_expired": "an expired invite",
                 "invite_revoked": "a revoked invite", "disabled": "disabled"}
        raise AppError(409, "WRONG_STATUS", f"You can't {action} someone who is {words[status]}.")


def not_yourself(admin: User, person: User, action: str) -> None:
    if person.id == admin.id:
        raise AppError(400, "NOT_YOURSELF", f"You can't {action} yourself.")


# ---------- Invites: resend, revoke, invite again ----------


@router.post("/users/{user_id}/resend")
async def resend_invite(user_id: int, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        person, invite, status = await person_and_status(db, admin, user_id)
        need(status, ("invite_sent", "invite_expired"), "resend an invite to")
        wait = await seconds_until_resend(db, person, "invite")
        if wait:
            raise AppError(429, "INVITE_RESEND_TOO_SOON", f"An invite was just sent. Wait {wait} seconds before sending another.")
        now = _now()
        used, since = resends_used(invite, now)
        if used >= MAX_RESENDS_PER_DAY:
            again = (since + timedelta(hours=24)).strftime("%d %b, %H:%M UTC")
            raise AppError(429, "INVITE_RESEND_LIMIT", f"You've resent this invite {MAX_RESENDS_PER_DAY} times in 24 hours. Try again after {again}.")

        hours = lifetime_hours(invite) if invite else config.INVITE_LINK_HOURS  # same expiry as before
        note = invite.note if invite else None
        token = await create_link(db, person, "invite", hours=hours, sent_by=admin, note=note, resends=used + 1, resends_since=since)
        await send_invite_email(person, link_url("invite", token), admin.full_name, hours, note)  # 503 → nothing saved
        await outbox.user_event(db, "user.invited", person, admin, role=person.role.name, expires_hours=hours, how="resend",
                                resends_today=used + 1)
        await db.commit()
        log.info("Admin %s resent the invite of user %s (%s/%s today)", admin.id, person.id, used + 1, MAX_RESENDS_PER_DAY)
        left = MAX_RESENDS_PER_DAY - used - 1
        return {"message": f"New invite sent to {mask_email(person.email)}. The old link no longer works. "
                           f"{left} resend{'' if left == 1 else 's'} left today."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "resending the invite", exc) from exc


@router.post("/users/{user_id}/revoke")
async def revoke_invite(user_id: int, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        person, invite, status = await person_and_status(db, admin, user_id)
        need(status, ("invite_sent", "invite_expired"), "revoke the invite of")
        if invite is None:  # an old invite whose link is long gone: make a row that says "revoked"
            await create_link(db, person, "invite", sent_by=admin)
            invite = await get_link(db, person, "invite")
        invite.revoked_at = _now()
        await outbox.user_event(db, "user.invite_revoked", person, admin)
        await db.commit()
        log.info("Admin %s revoked the invite of user %s", admin.id, person.id)
        return {"message": f"{person.full_name}'s invite is revoked: the link stops working now."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "revoking the invite", exc) from exc


class InviteAgainIn(BaseModel):
    expires_hours: InviteHours = 48
    note: str | None = None

    @field_validator("note")
    @classmethod
    def valid_note(cls, value: str | None) -> str | None:
        return clean_note(value)


@router.post("/users/{user_id}/invite-again")
async def invite_again(user_id: int, body: InviteAgainIn, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        person, _, status = await person_and_status(db, admin, user_id)
        need(status, ("invite_revoked",), "invite again")
        token = await create_link(db, person, "invite", hours=body.expires_hours, sent_by=admin, note=body.note)  # a fresh start
        await send_invite_email(person, link_url("invite", token), admin.full_name, body.expires_hours, body.note)
        await outbox.user_event(db, "user.invited", person, admin, role=person.role.name, expires_hours=body.expires_hours, how="again")
        await db.commit()
        log.info("Admin %s invited user %s again", admin.id, person.id)
        return {"message": f"New invite sent to {mask_email(person.email)}. It works for {hours_text(body.expires_hours)}."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "sending the invite", exc) from exc


# ---------- Disable and enable ----------


class DisableIn(BaseModel):
    reason: str | None = None  # e.g. "Left the company"; shown on the Users page

    @field_validator("reason")
    @classmethod
    def short_reason(cls, value: str | None) -> str | None:
        value = " ".join((value or "").split())
        if len(value) > 200:
            raise ValueError("must be at most 200 characters")
        return value or None


@router.post("/users/{user_id}/disable")
async def disable_user(user_id: int, body: DisableIn, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        person, _, status = await person_and_status(db, admin, user_id)
        not_yourself(admin, person, "disable")
        need(status, ("active",), "disable")
        now = _now()
        person.is_active = False
        person.disabled_at, person.disabled_by, person.disabled_reason = now, admin.id, body.reason
        await end_all_sessions(db, person.id)  # signed out everywhere, right now
        await db.execute(delete(LoginOtp).where(LoginOtp.user_id == person.id))  # half-finished sign-ins die
        await db.execute(update(MagicLink).where(MagicLink.user_id == person.id, MagicLink.used_at.is_(None),
                                                 MagicLink.revoked_at.is_(None)).values(revoked_at=now))  # open reset links die
        # Sessions end right here, not when a listener gets the event: a disabled person is out at once.
        # The event tells the audit log and the company's coordinators (their links may need a new owner).
        await outbox.user_event(db, "user.disabled", person, admin, role=person.role.name, reason=body.reason)
        await db.commit()
        log.info("Admin %s disabled user %s", admin.id, person.id)
        return {"message": f"{person.full_name} is disabled and signed out everywhere. Nothing of theirs was deleted."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "disabling the user", exc) from exc


@router.post("/users/{user_id}/enable")
async def enable_user(user_id: int, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        person, _, status = await person_and_status(db, admin, user_id)
        need(status, ("disabled",), "enable")
        person.is_active = True
        person.disabled_at = person.disabled_by = person.disabled_reason = None
        await outbox.user_event(db, "user.enabled", person, admin, role=person.role.name)
        await db.commit()
        log.info("Admin %s enabled user %s", admin.id, person.id)
        return {"message": f"{person.full_name} can sign in again, as a {person.role.name}."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "enabling the user", exc) from exc


# ---------- Role ----------


class RoleIn(BaseModel):
    role: Literal["coordinator", "member", "viewer"]  # INVITABLE_ROLES: admins aren't made or unmade here


@router.post("/users/{user_id}/role")
async def change_role(user_id: int, body: RoleIn, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        person, _, _ = await person_and_status(db, admin, user_id)
        not_yourself(admin, person, "change the role of")
        if person.role.name == ADMIN:
            raise AppError(400, "ADMIN_ROLE_FIXED", "An admin's role can't be changed here.")
        old_role = person.role.name
        person.role = await db.scalar(select(Role).where(Role.name == body.role))
        # A workspace role is never above the company role (migration 0012): bring theirs down with it.
        # A workspace that loses its only coordinator this way can be taken over by another coordinator.
        await db.execute(
            update(WorkspaceMember)
            .where(WorkspaceMember.user_id == person.id, func.snip_role_rank(WorkspaceMember.role) > func.snip_role_rank(body.role))
            .values(role=body.role)
            .execution_options(synchronize_session=False)  # Python can't evaluate snip_role_rank; nothing is loaded anyway
        )
        await outbox.user_event(db, "user.role_changed", person, admin, role=[old_role, body.role])
        await db.commit()  # takes effect on their very next request: the role is read from the database each time
        log.info("Admin %s made user %s a %s", admin.id, person.id, body.role)
        return {"message": f"{person.full_name} is now a {body.role}."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "changing the role", exc) from exc


# ---------- Reset link ----------


@router.post("/users/{user_id}/reset-link")
async def send_reset_link(user_id: int, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        person, _, status = await person_and_status(db, admin, user_id)
        if person.id == admin.id:
            raise AppError(400, "USE_FORGOT_PASSWORD", "To change your own password, sign out and use 'Forgot password'.")
        need(status, ("active",), "send a reset link to")
        wait = await seconds_until_resend(db, person, "reset")
        if wait:
            raise AppError(429, "LINK_RESEND_TOO_SOON", f"A link was just sent. Wait {wait} seconds before sending another.")

        token = await create_link(db, person, "reset", sent_by=admin)  # replaces any older reset link
        await send_reset_email(person, link_url("reset", token), sent_by=admin.full_name)  # 503 → nothing saved
        await outbox.user_event(db, "password.reset_requested", person, admin, how="admin_link")
        await db.commit()
        log.info("Admin %s sent a reset link to user %s", admin.id, person.id)
        return {"message": f"We emailed {person.full_name} a link to choose a new password ({mask_email(person.email)}). "
                           f"It works once, for {config.RESET_LINK_MINUTES} minutes."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "sending the reset link", exc) from exc
