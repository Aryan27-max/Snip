"""Routes: forgot password → magic link emailed → reset page → new password saved."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import LoginOtp, User
from middleware.auth import check_password, hash_password
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.validators import check_password_strength
from services.magic_link import create_link, find_valid_link, link_url, seconds_until_resend
from services.mailer import send_password_changed_email, send_reset_email
from services.pages import invalid_link_page, set_password_page

router = APIRouter(prefix="/auth", tags=["password"])
log = get_logger("routes.password")


# ---------- 1. Forgot password: email → magic link is emailed ----------


class ForgotIn(BaseModel):
    email: EmailStr  # company OR personal email: people forget their company email too


@router.post("/forgot-password")
async def forgot_password(body: ForgotIn, db: AsyncSession = Depends(get_db)):
    try:
        # Always the same answer, whether or not the email exists, so this route
        # can't be used to find out who has an account.
        answer = {
            "message": "If an active account uses this email, we sent a password reset link to its personal email. "
            f"It expires in {config.RESET_LINK_MINUTES} minutes."
        }

        email = body.email.lower()
        user = await db.scalar(select(User).where(or_(User.company_email == email, User.personal_email == email)))
        if user is None or not user.is_active:  # invited people set their first password with the invite link
            return answer
        if await seconds_until_resend(db, user, "reset"):  # a link was sent under 60 seconds ago
            return answer

        token = await create_link(db, user, "reset")
        await send_reset_email(user, link_url("reset", token))  # if this fails (503), nothing is committed
        await db.commit()
        return answer
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "sending the reset link", exc) from exc


# ---------- 2. The link opens this page (GET) ----------


@router.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(token: str = "", db: AsyncSession = Depends(get_db)):
    try:
        try:
            link = await find_valid_link(db, token, "reset")
        except AppError as error:
            return invalid_link_page(error, "reset")
        return set_password_page(link, token)
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "opening the reset page", exc) from exc


# ---------- 3. The page's form sends the new password here (POST) ----------


class ResetIn(BaseModel):
    token: str
    new_password: str
    confirm_password: str

    @field_validator("new_password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        return check_password_strength(value)


@router.post("/reset-password")
async def reset_password(body: ResetIn, db: AsyncSession = Depends(get_db)):
    try:
        link = await find_valid_link(db, body.token, "reset")  # 400 RESET_LINK_INVALID / RESET_LINK_EXPIRED
        user = link.user

        if body.new_password != body.confirm_password:
            raise AppError(400, "PASSWORDS_DONT_MATCH", "New password and confirm password are not the same.")
        if await check_password(body.new_password, user.password_hash):
            raise AppError(400, "SAME_AS_OLD_PASSWORD", "Choose a password different from your current one.")

        user.password_hash = await hash_password(body.new_password)
        await db.delete(link)  # the link works only once
        await db.execute(delete(LoginOtp).where(LoginOtp.user_id == user.id))  # cancel any half-finished login
        await db.commit()
        log.info("Password reset for %s", user.username)

        # Tell the user. The password is already saved, so a failed email doesn't undo it.
        when = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
        try:
            await send_password_changed_email(user, when)
        except Exception as exc:  # logged, but the new password stays saved
            log.warning("Password changed for %s, but the notice email failed: %r", user.username, exc)

        return {"message": "Your password has been changed. Log in with your new password."}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "saving your new password", exc) from exc
