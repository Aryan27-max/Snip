"""Routes: forgot password -> magic link email -> reset page -> new password saved."""

import html
from datetime import datetime, timezone
from pathlib import Path
from string import Template

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import LoginOtp, User
from middleware.auth import check_password, hash_password
from middleware.errors import AppError
from routes.auth import check_password_strength, mask_email
from services.mailer import send_password_changed_email, send_reset_email
from services.reset import create_reset_token, find_valid_token, minutes_left

router = APIRouter(prefix="/auth", tags=["password"])

TEMPLATES = Path(__file__).parent.parent / "templates"
RESET_PAGE = Template((TEMPLATES / "reset_page.html").read_text())
INVALID_PAGE = Template((TEMPLATES / "reset_link_invalid.html").read_text())


# ---------- 1. Forgot password: email -> magic link is emailed ----------


class ForgotIn(BaseModel):
    email: EmailStr


@router.post("/forgot-password")
async def forgot_password(body: ForgotIn, db: AsyncSession = Depends(get_db)):
    # Always the same answer, whether or not the email exists, so this route
    # can't be used to find out who has an account.
    answer = {
        "message": "If an account exists for this email, we sent a password reset link. "
        f"It expires in {config.RESET_LINK_MINUTES} minutes."
    }

    user = await db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None:
        return answer

    token = await create_reset_token(db, user)
    if token is None:  # a link was sent under 60 seconds ago: don't send another
        return answer

    link = f"{config.APP_BASE_URL}/auth/reset-password?token={token}"
    await send_reset_email(user, link)  # if this fails (503), nothing is committed
    await db.commit()
    return answer


# ---------- 2. The link opens this page (GET) ----------


@router.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(token: str = "", db: AsyncSession = Depends(get_db)):
    """What the browser shows when the user clicks the link in the email."""
    try:
        row = await find_valid_token(db, token)
    except AppError as error:
        return HTMLResponse(INVALID_PAGE.substitute(message=html.escape(error.message)), status_code=error.status_code)

    page = RESET_PAGE.substitute(
        email=html.escape(mask_email(row.user.email)),
        minutes_left=minutes_left(row),
        token=html.escape(token),
    )
    return HTMLResponse(page)


# ---------- 3. The page's form sends the new password here (POST) ----------


class ResetIn(BaseModel):
    token: str
    new_password: str
    confirm_password: str

    @field_validator("new_password")
    @classmethod
    def strong_password(cls, pw: str) -> str:
        return check_password_strength(pw)


@router.post("/reset-password")
async def reset_password(body: ResetIn, db: AsyncSession = Depends(get_db)):
    row = await find_valid_token(db, body.token)  # RESET_LINK_INVALID / RESET_LINK_EXPIRED
    user = row.user

    if body.new_password != body.confirm_password:
        raise AppError(400, "PASSWORDS_DONT_MATCH", "New password and confirm password are not the same.")
    if await check_password(body.new_password, user.password_hash):
        raise AppError(400, "SAME_AS_OLD_PASSWORD", "Choose a password different from your current one.")

    user.password_hash = await hash_password(body.new_password)
    await db.delete(row)  # the link works only once
    await db.execute(delete(LoginOtp).where(LoginOtp.user_id == user.id))  # cancel any half-finished login
    await db.commit()

    # Tell the user. The password is already saved, so a failed email doesn't undo it.
    when = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    try:
        await send_password_changed_email(user, when)
    except AppError:
        pass

    return {"message": "Your password has been changed. Log in with your new password."}
