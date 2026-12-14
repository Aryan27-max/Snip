"""Routes: the admin invites people, and an invited person activates their account.

    admin:   POST /invites          → creates an inactive user, emails them an activation link
             GET  /invites          → lists people who haven't activated yet
             POST /invites/resend   → emails a fresh link (the old one stops working)
    anyone:  GET  /auth/link        → who a link belongs to (for the frontend page)
    invitee: GET  /auth/activate    → the page the link opens (password + confirm)
             POST /auth/activate    → sets the password, makes the company email, activates
"""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import MagicLink, User
from middleware.auth import hash_password, require_roles
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.validators import check_full_name, check_password_strength, check_username, mask_email
from services.company_email import generate_company_email
from services.magic_link import create_link, find_valid_link, link_url, seconds_until_resend
from services.mailer import send_invite_email, send_welcome_email
from services.pages import invalid_link_page, set_password_page
from services.users import ensure_new_user, new_invited_user, user_info

router = APIRouter(tags=["invites"])
log = get_logger("routes.invites")
admin_only = require_roles("admin")


# ---------- 1. Admin invites a person ----------


class InviteIn(BaseModel):
    full_name: str
    username: str
    personal_email: EmailStr
    role: Literal["maintainer", "user", "viewer"] = "viewer"

    @field_validator("full_name")
    @classmethod
    def valid_full_name(cls, value: str) -> str:
        return check_full_name(value)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str) -> str:
        return check_username(value)


@router.post("/invites", status_code=201)
async def invite_user(body: InviteIn, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        await ensure_new_user(db, body.username, body.personal_email)  # 409 USERNAME_TAKEN / EMAIL_TAKEN

        # The new user joins the ADMIN'S company: the tenant comes from the admin's token, not the body.
        user = await new_invited_user(
            db, admin.company, body.role, body.full_name, body.username, body.personal_email, invited_by=admin
        )
        token = await create_link(db, user, "invite")
        await send_invite_email(user, link_url("invite", token), invited_by=admin.full_name)
        await db.commit()  # only after the email went out
        log.info("Admin %s invited %s as %s", admin.username, user.username, user.role.name)

        return {
            "message": f"Invite sent to {mask_email(user.personal_email)}. The link works for 48 hours.",
            "user": user_info(user),
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "sending the invite", exc) from exc


# ---------- 2. Admin sees who hasn't activated yet ----------


@router.get("/invites")
async def pending_invites(admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        rows = (
            await db.execute(
                select(User, MagicLink.expires_at)
                .outerjoin(MagicLink, (MagicLink.user_id == User.id) & (MagicLink.purpose == "invite"))
                .where(User.company_id == admin.company_id, User.is_active.is_(False))
                .order_by(User.id)
            )
        ).all()
        now = datetime.now(timezone.utc)
        return {
            "pending": [
                {
                    "username": user.username,
                    "full_name": user.full_name,
                    "personal_email": user.personal_email,
                    "role": user.role.name,
                    # no link, or an old one → the admin should resend
                    "link_status": "valid" if expires_at and expires_at > now else "expired",
                    "link_expires_at": expires_at.isoformat() if expires_at else None,
                }
                for user, expires_at in rows
            ]
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "listing pending invites", exc) from exc


# ---------- 3. Admin resends an invite ----------


class ResendInviteIn(BaseModel):
    username: str


@router.post("/invites/resend")
async def resend_invite(body: ResendInviteIn, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        # Only people in the admin's own company: another tenant's users look like they don't exist.
        user = await db.scalar(
            select(User).where(func.lower(User.username) == body.username.strip().lower(), User.company_id == admin.company_id)
        )
        if user is None:
            raise AppError(404, "USER_NOT_FOUND", f"No one called '{body.username}' in your company.")
        if user.is_active:
            raise AppError(409, "ALREADY_ACTIVE", f"'{user.username}' has already activated their account.")
        wait = await seconds_until_resend(db, user, "invite")
        if wait:
            raise AppError(429, "INVITE_RESEND_TOO_SOON", f"An invite was just sent. Wait {wait} seconds before sending another.")

        token = await create_link(db, user, "invite")  # the old link stops working
        await send_invite_email(user, link_url("invite", token), invited_by=admin.full_name)
        await db.commit()
        return {"message": f"New invite sent to {mask_email(user.personal_email)}. The old link no longer works."}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "resending the invite", exc) from exc


# ---------- Link info, for the frontend's set-password page ----------


@router.get("/auth/link")
async def link_info(token: str, purpose: Literal["invite", "reset"], db: AsyncSession = Depends(get_db)):
    """Says who a link belongs to, so the page can greet them ("Hi Meena, Priya added you to Acme Retail").
    Read-only: the link is NOT used up. Raises INVITE_/RESET_LINK_INVALID or _EXPIRED like the POST routes."""
    try:
        link = await find_valid_link(db, token, purpose)
        user = link.user
        inviter = await db.scalar(select(User.full_name).where(User.id == user.invited_by)) if user.invited_by else None
        return {
            "purpose": purpose,
            "full_name": user.full_name,
            "company": user.company.name,
            "role": user.role.name,
            "invited_by": inviter,  # None: they registered the company themselves
            "personal_email": mask_email(user.personal_email),
            "expires_at": link.expires_at.isoformat(),
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "reading the link", exc) from exc


# ---------- 4. The invitee clicks the link: a page to set the password (GET) ----------


@router.get("/auth/activate", response_class=HTMLResponse)
async def activate_page(token: str = "", db: AsyncSession = Depends(get_db)):
    try:
        try:
            link = await find_valid_link(db, token, "invite")
        except AppError as error:
            return invalid_link_page(error, "invite")
        return set_password_page(link, token)
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "opening the activation page", exc) from exc


# ---------- 5. The page's form sends the password here (POST) ----------


class ActivateIn(BaseModel):
    token: str
    password: str
    confirm_password: str

    @field_validator("password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        return check_password_strength(value)


@router.post("/auth/activate")
async def activate(body: ActivateIn, db: AsyncSession = Depends(get_db)):
    try:
        link = await find_valid_link(db, body.token, "invite")  # 400 INVITE_LINK_INVALID / INVITE_LINK_EXPIRED
        if body.password != body.confirm_password:
            raise AppError(400, "PASSWORDS_DONT_MATCH", "Password and confirm password are not the same.")

        user = link.user
        user.password_hash = await hash_password(body.password)
        user.company_email = await generate_company_email(db, user.full_name, user.company.domain)  # ag2045@oracle.com
        user.is_active = True
        user.activated_at = datetime.now(timezone.utc)
        await db.delete(link)  # the link works once
        await db.commit()
        log.info("User %s activated (company email %s)", user.username, user.company_email)

        # Tell them their login email. The account is already active, so a failed email doesn't undo anything.
        try:
            await send_welcome_email(user)
        except Exception as exc:  # logged, but the activation stays done
            log.warning("Activated %s, but the welcome email failed: %r", user.username, exc)

        return {
            "message": f"Your account is active. Log in with your company email {user.company_email}.",
            "company_email": user.company_email,
            "user": user_info(user),
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "activating your account", exc) from exc
