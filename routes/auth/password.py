"""Routes: choosing a new password when you've forgotten it.

Two ways in (PRD v1.1 section 03):

    By yourself, with a code
        POST /auth/forgot-password          {email}  → a 6-digit code is emailed (purpose reset, 10 minutes)
        POST /auth/forgot-password/reset    {email, otp, new_password, confirm_password}

    From your admin, with a link (routes/org/users.py sends it; valid RESET_LINK_MINUTES = 30)
        GET  /auth/reset-password?token=…   the backend's own page (the frontend has its own, same API)
        POST /auth/reset-password           {token, new_password, confirm_password}

Either way: the new password must pass services/auth/passwords.py, every session of that person ends
(all browsers are signed out), any half-finished sign-in codes die, and a "password changed" email goes out.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import LoginOtp, MagicLink, User
from middleware.auth import check_password, hash_password
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.validators import check_password_strength
from services.messaging import outbox
from services.auth.magic_link import find_valid_link
from services.notify.mailer import send_otp_email, send_password_changed_email
from services.auth.otp import create_otp, seconds_until_resend, use_otp
from services.auth.pages import invalid_link_page, set_password_page
from services.auth.passwords import ensure_password_allowed
from services.rate_limit import limit_auth
from services.auth.sessions import end_all_sessions
from services.org.users import find_by_email

router = APIRouter(prefix="/auth", tags=["password"])
log = get_logger("routes.auth.password")


class NewPasswordIn(BaseModel):
    new_password: str
    confirm_password: str

    @field_validator("new_password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        return check_password_strength(value)


async def save_new_password(db: AsyncSession, user: User, body: NewPasswordIn) -> dict:
    """The part both ways share. Commits, then emails "your password was changed"."""
    if body.new_password != body.confirm_password:
        raise AppError(400, "PASSWORDS_DONT_MATCH", "New password and confirm password are not the same.")
    await ensure_password_allowed(body.new_password, user.email, user.full_name, user.company.name)
    if await check_password(body.new_password, user.password_hash):
        raise AppError(400, "SAME_AS_OLD_PASSWORD", "Choose a password different from your current one.")

    user.password_hash = await hash_password(body.new_password)
    await end_all_sessions(db, user.id)  # every browser signs in again with the new password
    await db.execute(delete(LoginOtp).where(LoginOtp.user_id == user.id))  # half-finished sign-ins die
    await db.execute(  # any other open reset link stops working (kept, so its page says why)
        update(MagicLink)
        .where(MagicLink.user_id == user.id, MagicLink.purpose == "reset", MagicLink.used_at.is_(None), MagicLink.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    await db.commit()
    log.info("Password changed for user %s; all their sessions ended", user.id)

    when = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    try:
        await send_password_changed_email(user, when)
    except Exception as exc:  # logged, but the new password stays saved
        log.warning("Password changed for user %s, but the notice email failed: %r", user.id, exc)
    return {"message": "Your password has been changed and you've been signed out everywhere. Sign in with your new password."}


# ---------- 1. By yourself: email → code → new password ----------


class ForgotIn(BaseModel):
    email: EmailStr  # the work email


@router.post("/forgot-password")
async def forgot_password(body: ForgotIn, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        await limit_auth(request, body.email)  # 429 after 5 tries per email / 20 per IP in 15 minutes
        # Always the same answer, whether or not the email has an account.
        answer = {
            "message": "If an active account uses this email, we emailed it a 6-digit code. "
            f"It expires in {config.OTP_MINUTES} minutes.",
            "otp_expires_in_minutes": config.OTP_MINUTES,
        }
        user = await find_by_email(db, body.email)
        if user is None or not user.is_active:  # invited people set their first password with the invite link
            return answer
        if await seconds_until_resend(db, user, "reset"):  # a code went out under a minute ago
            return answer
        code = await create_otp(db, user, "reset")
        await send_otp_email(user, code, purpose="reset")  # if this fails (503), nothing is saved
        await outbox.user_event(db, "password.reset_requested", user, how="forgot_password")  # for the audit log
        await db.commit()
        return answer
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "sending your reset code", exc) from exc


class ResetByCodeIn(NewPasswordIn):
    email: EmailStr
    otp: str


@router.post("/forgot-password/reset")
async def reset_with_code(body: ResetByCodeIn, db: AsyncSession = Depends(get_db)):
    try:
        user = await find_by_email(db, body.email)
        # Check the password rules before using up the code, so a weak password doesn't cost a code.
        if body.new_password != body.confirm_password:
            raise AppError(400, "PASSWORDS_DONT_MATCH", "New password and confirm password are not the same.")
        user = await use_otp(db, user if user is not None and user.is_active else None, "reset", body.otp)
        return await save_new_password(db, user, body)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "saving your new password", exc) from exc


# ---------- 2. From your admin: the link opens this page (GET) ----------


@router.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(token: str = "", db: AsyncSession = Depends(get_db)):
    try:
        try:
            link = await find_valid_link(db, token, "reset")
        except AppError as error:
            return invalid_link_page(error, "reset")
        return set_password_page(link, token)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "opening the reset page", exc) from exc


class ResetByLinkIn(NewPasswordIn):
    token: str


@router.post("/reset-password")
async def reset_with_link(body: ResetByLinkIn, db: AsyncSession = Depends(get_db)):
    try:
        link = await find_valid_link(db, body.token, "reset")  # 400 invalid · 410 used / revoked / expired / disabled
        if body.new_password == body.confirm_password:  # (a mismatch is reported below, without using the link)
            link.used_at = datetime.now(timezone.utc)  # it works once; saved by save_new_password's commit
        return await save_new_password(db, link.user, body)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "saving your new password", exc) from exc
