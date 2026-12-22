"""Routes: the admin invites people, and an invited person activates their account.

    admin:   POST /invites           {full_name, email, role, expires_hours, note}
                                     → creates the person (not active yet) and emails them a one-time link
                                       (only to an address on the company's own domain: PRD FR-T3)
             POST /invites/preview   the same fields → the email exactly as it would be sent (FR-I1)
    anyone:  GET  /auth/link         who a link belongs to (for the frontend's set-password page)
    invitee: GET  /auth/activate     the backend's own set-password page
             POST /auth/activate     sets the password, activates, and SIGNS THEM IN (FR-I5): the link
                                     itself proves they own the inbox, so no code is asked

Resend, Revoke and "Invite again" act on a person, so they're in routes/org/users.py.
"""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import User
from middleware.auth import hash_password
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import Action, require
from routes.validators import check_full_name, check_password_strength, mask_email
from services.messaging import outbox
from services.auth.magic_link import INVITE_HOURS_CHOICES, create_link, find_valid_link, hours_text, link_url
from services.notify.mailer import render_invite_email, send_invite_email, send_welcome_email
from services.auth.pages import invalid_link_page, set_password_page
from services.auth.passwords import ensure_password_allowed
from services.auth.sessions import session_info, start_session
from services.org.users import ensure_company_domain, ensure_email_free, new_user, user_info

router = APIRouter(tags=["invites"])
log = get_logger("routes.org.invites")
admin_only = require(Action.MANAGE_USERS)

InviteHours = Literal[24, 48, 168]  # INVITE_HOURS_CHOICES: 24 hours, 48 hours, 7 days


def clean_note(note: str | None) -> str | None:
    """Trimmed, at most 300 characters, and None when empty. It's escaped when the email is made."""
    note = (note or "").strip()
    if len(note) > 300:
        raise ValueError("must be at most 300 characters")
    return note or None


# ---------- 1. Admin invites a person ----------


class InviteIn(BaseModel):
    full_name: str
    email: EmailStr  # their work email: must end in @<company domain>
    role: Literal["coordinator", "member", "viewer"] = "viewer"  # INVITABLE_ROLES in middleware/permissions.py
    expires_hours: InviteHours = 48
    note: str | None = Field(default=None)

    @field_validator("full_name")
    @classmethod
    def valid_full_name(cls, value: str) -> str:
        return check_full_name(value)

    @field_validator("note")
    @classmethod
    def valid_note(cls, value: str | None) -> str | None:
        return clean_note(value)


@router.post("/invites", status_code=201)
async def invite_user(body: InviteIn, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        # The new person joins the ADMIN'S company: the tenant comes from the admin's session, not the body.
        ensure_company_domain(admin.company, body.email)  # 400 WRONG_DOMAIN
        await ensure_email_free(db, body.email)  # 409 EMAIL_TAKEN
        user = await new_user(db, admin.company, body.role, body.full_name, body.email, invited_by=admin)
        token = await create_link(db, user, "invite", hours=body.expires_hours, sent_by=admin, note=body.note)
        await send_invite_email(user, link_url("invite", token), admin.full_name, body.expires_hours, body.note)
        await outbox.user_event(db, "user.invited", user, admin, role=user.role.name, expires_hours=body.expires_hours, how="invite")
        await db.commit()  # only after the email went out; the event goes with it
        log.info("Admin %s invited user %s as %s (%s h)", admin.id, user.id, user.role.name, body.expires_hours)
        return {
            "message": f"Invite sent to {mask_email(user.email)}. The link works for {hours_text(body.expires_hours)}.",
            "user": user_info(user),
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "sending the invite", exc) from exc


class PreviewIn(BaseModel):
    full_name: str = ""
    role: Literal["coordinator", "member", "viewer"] = "viewer"
    expires_hours: InviteHours = 48
    note: str | None = None

    @field_validator("note")
    @classmethod
    def valid_note(cls, value: str | None) -> str | None:
        return clean_note(value)


@router.post("/invites/preview")
async def preview_invite(body: PreviewIn, admin: User = Depends(admin_only)):
    """The invite email as it would be sent, with a stand-in link. Sends nothing, saves nothing."""
    subject, html_body, text_body = render_invite_email(
        full_name=" ".join(body.full_name.split()) or "there", company=admin.company.name, role=body.role,
        invited_by=admin.full_name, link=link_url("invite", "…your-one-time-link…"), hours=body.expires_hours, note=body.note,
    )
    return {"subject": subject, "html": html_body, "text": text_body}


# ---------- 2. Link info, for the frontend's set-password page ----------


@router.get("/auth/link")
async def link_info(token: str, purpose: Literal["invite", "reset"], db: AsyncSession = Depends(get_db)):
    """Says who a link belongs to, so the page can greet them ("Hi Meena, Priya added you to Acme Retail").
    Read-only: the link is NOT used up. A link that can't be used says why (services/auth/magic_link.py)."""
    try:
        link = await find_valid_link(db, token, purpose)
        user = link.user
        sender = await db.scalar(select(User.full_name).where(User.id == (link.sent_by or user.invited_by)))
        return {
            "purpose": purpose,
            "full_name": user.full_name,
            "company": user.company.name,
            "role": user.role.name,
            "invited_by": sender,
            "email": user.email,  # the link's owner: what they'll sign in with
            "email_verified": True,  # they opened a link that only reached this inbox (FR-I5's badge)
            "note": link.note,
            "expires_at": link.expires_at.isoformat(),
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "reading the link", exc) from exc


# ---------- 3. The invitee opens the link: the backend's own page (GET) ----------


@router.get("/auth/activate", response_class=HTMLResponse)
async def activate_page(token: str = "", db: AsyncSession = Depends(get_db)):
    try:
        try:
            link = await find_valid_link(db, token, "invite")
        except AppError as error:
            return invalid_link_page(error, "invite")
        return set_password_page(link, token)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "opening the activation page", exc) from exc


# ---------- 4. The password is sent here (POST): active, and signed in ----------


class ActivateIn(BaseModel):
    token: str
    password: str
    confirm_password: str

    @field_validator("password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        return check_password_strength(value)


@router.post("/auth/activate")
async def activate(body: ActivateIn, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    try:
        link = await find_valid_link(db, body.token, "invite")  # 400 invalid · 410 used / revoked / expired / disabled
        if body.password != body.confirm_password:
            raise AppError(400, "PASSWORDS_DONT_MATCH", "Password and confirm password are not the same.")

        user = link.user
        await ensure_password_allowed(body.password, user.email, user.full_name, user.company.name)
        now = datetime.now(timezone.utc)
        user.password_hash = await hash_password(body.password)
        user.is_active = True
        user.activated_at = now
        link.used_at = now  # the link works once (kept, so opening it again says "already used")
        row = await start_session(db, response, request, user, "invite")  # commits; sets the cookies
        log.info("User %s activated and signed in", user.id)

        # Tell them their sign-in email. The account is already active, so a failed email doesn't undo anything.
        try:
            await send_welcome_email(user)
        except Exception as exc:
            log.warning("Activated user %s, but the welcome email failed: %r", user.id, exc)

        return {
            "message": f"Welcome to {user.company.name}, {user.full_name}. You're signed in.",
            "email": user.email,
            "signed_in": True,
            "user": user_info(user),
            "session": session_info(row),
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "activating your account", exc) from exc


assert set(INVITE_HOURS_CHOICES) == {24, 48, 168}  # keep InviteHours above in step
