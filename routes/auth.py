"""Routes: log in (password, then an emailed code), and see who you are.

There's no self sign-up any more: people join by invite (see routes/invites.py).
You log in with your COMPANY email (ag2045@oracle.com); the code goes to your PERSONAL email.
"""

import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import User
from middleware.auth import check_password, create_token, get_current_user
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.validators import mask_email
from services.mailer import send_otp_email
from services.otp import create_otp, get_pending_otp, verify_otp
from services.users import user_info

router = APIRouter(prefix="/auth", tags=["auth"])
log = get_logger("routes.auth")


async def find_login_user(db: AsyncSession, email: str) -> User:
    """Finds the user by COMPANY email. Gives a helpful error if they typed something else."""
    email = email.lower()
    user = await db.scalar(select(User).where(User.company_email == email))
    if user is not None:
        if not user.is_active:
            raise AppError(403, "ACCOUNT_NOT_ACTIVE", "This account is not active.")
        return user

    # Not a company email. Was it a personal email?
    by_personal = await db.scalar(select(User).where(User.personal_email == email))
    if by_personal is not None and not by_personal.is_active:
        raise AppError(
            403, "ACCOUNT_NOT_ACTIVE", "This account isn't activated yet. Open the invite link in your email first."
        )
    if by_personal is not None:
        raise AppError(
            400, "USE_COMPANY_EMAIL",
            "Log in with your company email (it looks like ag2045@oracle.com). We emailed it to you when you activated.",
        )
    # Note: real apps often send one vague error for every case, so the login form can't be
    # used to find out which emails have accounts. These detailed errors are for learning.
    raise AppError(404, "USER_NOT_FOUND", "No account with this email.")


# ---------- Login step 1: company email + password → a code is emailed ----------


class LoginIn(BaseModel):
    email: EmailStr  # the company email
    password: str


@router.post("/login")
async def login(body: LoginIn, db: AsyncSession = Depends(get_db)):
    try:
        user = await find_login_user(db, body.email)
        if not await check_password(body.password, user.password_hash):
            raise AppError(401, "WRONG_PASSWORD", "The password is incorrect.")

        code = await create_otp(db, user)  # saved, but not committed yet
        await send_otp_email(user, code)  # to the personal email; if this fails (503), nothing is committed
        await db.commit()

        return {
            "message": f"Password correct. We emailed a 6-digit code to {mask_email(user.personal_email)}.",
            "otp_required": True,
            "otp_expires_in_minutes": config.OTP_MINUTES,
            "next_step": "POST /auth/login/verify with your company email and the code",
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "checking your password and sending the code", exc) from exc


# ---------- Login step 2: company email + code → the JWT ----------


class VerifyIn(BaseModel):
    email: EmailStr
    otp: str

    @field_validator("otp")
    @classmethod
    def six_digits(cls, otp: str) -> str:
        if not re.fullmatch(r"\d{6}", otp):
            raise ValueError("must be exactly 6 digits")
        return otp


@router.post("/login/verify")
async def verify_login(body: VerifyIn, db: AsyncSession = Depends(get_db)):
    try:
        user = await find_login_user(db, body.email)
        await verify_otp(db, user, body.otp)  # raises an error unless the code is right
        await db.commit()  # the used code is deleted
        log.info("%s signed in with password + code", user.username)

        return {
            "message": f"Hi, {user.full_name} from {user.company.name}",
            "access_token": create_token(user),
            "token_type": "bearer",
            "expires_in_minutes": config.TOKEN_MINUTES,
            "user": user_info(user),
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "checking your login code", exc) from exc


# ---------- Send a new code (only while a login is in progress) ----------


class ResendIn(BaseModel):
    email: EmailStr


@router.post("/login/resend")
async def resend_code(body: ResendIn, db: AsyncSession = Depends(get_db)):
    try:
        user = await find_login_user(db, body.email)
        # Resend only works after step 1 (the password) and before the code expires.
        # Otherwise it would let someone skip the password.
        pending = await get_pending_otp(db, user)
        if pending is None:
            raise AppError(400, "OTP_NOT_REQUESTED", "No login is in progress. Log in with your email and password first.")
        if datetime.now(timezone.utc) > pending.expires_at:
            raise AppError(401, "OTP_EXPIRED", "Your login timed out. Log in again with your email and password.")

        code = await create_otp(db, user)  # 429 if the last code was sent under 60 seconds ago
        await send_otp_email(user, code)
        await db.commit()
        return {
            "message": f"We emailed a new code to {mask_email(user.personal_email)}. The old code no longer works.",
            "otp_expires_in_minutes": config.OTP_MINUTES,
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "sending a new login code", exc) from exc


# ---------- Who am I ----------


@router.get("/me")
async def me(user: User = Depends(get_current_user)):
    try:
        return {"message": f"Hi, {user.full_name} from {user.company.name}", "user": user_info(user)}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(None, "loading your account", exc) from exc
