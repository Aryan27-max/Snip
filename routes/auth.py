"""Routes: register a user, log in (password, then emailed code), see who you are."""

import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import Role, User
from middleware.auth import check_password, create_token, get_current_user, hash_password
from middleware.errors import AppError
from routes.companies import find_company
from services.mailer import send_otp_email
from services.otp import create_otp, get_pending_otp, verify_otp

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------- What the request bodies must look like (Pydantic = Python's Zod) ----------


def check_password_strength(pw: str) -> str:
    """The password rules. Used by register and by reset-password."""
    if not 8 <= len(pw) <= 64:
        raise ValueError("must be 8 to 64 characters")
    if not re.search(r"[A-Z]", pw):
        raise ValueError("needs at least one uppercase letter")
    if not re.search(r"[a-z]", pw):
        raise ValueError("needs at least one lowercase letter")
    if not re.search(r"[0-9]", pw):
        raise ValueError("needs at least one number")
    if not re.search(r"[^A-Za-z0-9]", pw):
        raise ValueError("needs at least one special character")
    return pw


class RegisterIn(BaseModel):
    company_name: str
    username: str = Field(min_length=3, max_length=50)
    email: EmailStr
    password: str
    role: Literal["maintainer", "user", "viewer"] = "viewer"  # ignored for a company's first user

    @field_validator("password")
    @classmethod
    def strong_password(cls, pw: str) -> str:
        return check_password_strength(pw)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


def user_info(user: User) -> dict:
    """What we send back about a user. Never the password hash."""
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role.name,
        "company": user.company.name,
    }


# ---------- Routes ----------


@router.post("/register", status_code=201)
async def register(body: RegisterIn, db: AsyncSession = Depends(get_db)):
    # 1. The company must exist.
    company = await find_company(db, body.company_name)
    if company is None:
        raise AppError(404, "COMPANY_NOT_FOUND", f"No company named '{body.company_name}'. Register it first.")

    # 2. The email must be new.
    email = body.email.lower()
    if await db.scalar(select(User).where(User.email == email)):
        raise AppError(409, "USER_ALREADY_EXISTS", f"'{email}' is already registered.")

    # 3. The company's first user is its admin. Everyone else gets the role they asked for.
    user_count = await db.scalar(select(func.count()).select_from(User).where(User.company_id == company.id))
    role_name = "admin" if user_count == 0 else body.role
    role = await db.scalar(select(Role).where(Role.name == role_name))

    # 4. Hash the password and save the user.
    user = User(
        company=company,
        role=role,
        username=body.username,
        email=email,
        password_hash=await hash_password(body.password),
    )
    db.add(user)
    await db.commit()
    return {"message": f"Hi, {user.username} from {company.name}", "user": user_info(user)}


async def find_user(db: AsyncSession, email: str) -> User:
    user = await db.scalar(select(User).where(User.email == email.lower()))
    # Note: real apps often send the same error for "no such email" and "wrong password",
    # so nobody can use the login form to find out which emails are registered.
    if user is None:
        raise AppError(404, "USER_NOT_FOUND", "No account with this email.")
    return user


def mask_email(email: str) -> str:
    """riya@gmail.com -> r***@gmail.com, so the reply doesn't show the full address."""
    name, domain = email.split("@", 1)
    return f"{name[0]}***@{domain}"


# ---------- Login step 1: email + password -> a code is emailed ----------


@router.post("/login")
async def login(body: LoginIn, db: AsyncSession = Depends(get_db)):
    user = await find_user(db, body.email)
    if not await check_password(body.password, user.password_hash):
        raise AppError(401, "WRONG_PASSWORD", "The password is incorrect.")

    code = await create_otp(db, user)  # saved, but not committed yet
    await send_otp_email(user, code)  # if this fails (503), nothing is committed
    await db.commit()

    return {
        "message": f"Password correct. We emailed a 6-digit code to {mask_email(user.email)}.",
        "otp_required": True,
        "otp_expires_in_minutes": config.OTP_MINUTES,
        "next_step": "POST /auth/login/verify with your email and the code",
    }


# ---------- Login step 2: email + code -> the JWT ----------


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
    user = await find_user(db, body.email)
    await verify_otp(db, user, body.otp)  # raises an error unless the code is right
    await db.commit()  # the used code is deleted

    return {
        "message": f"Hi, {user.username} from {user.company.name}",
        "access_token": create_token(user),
        "token_type": "bearer",
        "expires_in_minutes": config.TOKEN_MINUTES,
        "user": user_info(user),
    }


# ---------- Send a new code (only while a login is in progress) ----------


class ResendIn(BaseModel):
    email: EmailStr


@router.post("/login/resend")
async def resend_code(body: ResendIn, db: AsyncSession = Depends(get_db)):
    user = await find_user(db, body.email)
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
        "message": f"We emailed a new code to {mask_email(user.email)}. The old code no longer works.",
        "otp_expires_in_minutes": config.OTP_MINUTES,
    }


@router.get("/me")
async def me(user: User = Depends(get_current_user)):
    return {"message": f"Hi, {user.username} from {user.company.name}", "user": user_info(user)}
