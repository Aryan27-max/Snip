"""Routes: sign in, see who you are, sign out.

Two ways to sign in (PRD v1.1 section 03), both with your work email:

    with your password          POST /auth/login            {email, password}
        members, coordinators, viewers → signed in at once
        admins                         → a code is emailed (purpose second_step), then
                                         POST /auth/login/verify  {email, otp}  → signed in
    with an emailed code        POST /auth/code             {email}         → a code is emailed (purpose signin)
                                POST /auth/code/verify      {email, otp}    → signed in
        not for admins: they always need their password AND a code

Signed in means: a row in the sessions table, and the httpOnly snip_session cookie (services/auth/sessions.py).

    GET  /auth/me                     who you are, and your session
    POST /auth/logout                 sign out this browser
    POST /auth/logout-everywhere      sign out every browser (after a lost laptop, say)

Generic answers (PRD FR-A4): a wrong email, a wrong password and an account that isn't active all get
the same "Email or password is incorrect.", and a check against a decoy hash makes them take the same
time. Asking for a code always gets the same answer, whether or not the account exists.
"""

import re
from typing import Literal

from fastapi import APIRouter, Cookie, Depends, Request, Response
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import User
from middleware.auth import check_password_or_decoy, get_current_user
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import ADMIN
from routes.validators import mask_email
from services.notify.mailer import send_otp_email
from services.auth.otp import create_otp, get_pending_otp, seconds_until_resend, use_otp
from services.rate_limit import limit_auth
from services.auth.sessions import COOKIE_NAME, clear_cookies, end_all_sessions, end_session, session_info, start_session
from services.org.users import find_by_email, user_info

router = APIRouter(prefix="/auth", tags=["auth"])
log = get_logger("routes.auth.auth")

WRONG_LOGIN = "Email or password is incorrect."
CODE_SENT = "If an active account uses this email, we emailed it a 6-digit code. Admins: sign in with your password."


async def active_user(db: AsyncSession, email: str) -> User | None:
    """The active person with this work email, or None (no account, or not active yet)."""
    user = await find_by_email(db, email)
    return user if user is not None and user.is_active else None


async def signed_in(db: AsyncSession, request: Request, response: Response, user: User, method: str) -> dict:
    """Starts the session (sets the cookies) and gives the answer every sign-in route returns."""
    row = await start_session(db, response, request, user, method)
    log.info("User %s signed in (%s)", user.id, method)
    return {
        "message": f"Hi, {user.full_name} from {user.company.name}",
        "signed_in": True,
        "user": user_info(user),
        "session": session_info(row),
    }


class EmailIn(BaseModel):
    email: EmailStr  # the work email


class CodeIn(EmailIn):
    otp: str

    @field_validator("otp")
    @classmethod
    def six_digits(cls, otp: str) -> str:
        if not re.fullmatch(r"\d{6}", otp):
            raise ValueError("must be exactly 6 digits")
        return otp


# ---------- 1. Password ----------


class LoginIn(EmailIn):
    password: str


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    try:
        await limit_auth(request, body.email)  # 429 after 5 tries per email / 20 per IP in 15 minutes
        user = await find_by_email(db, body.email)
        # Always run bcrypt (against a decoy when there's no account) so every failure takes as long.
        right = await check_password_or_decoy(body.password, user.password_hash if user else None)
        if right and user is not None and user.disabled_at is not None:
            # Only someone who knows the password learns the account is disabled (PRD FR-A5).
            raise AppError(403, "ACCOUNT_DISABLED", "Your account has been disabled. Ask your company admin.")
        if not right or user is None or not user.is_active:
            log.info("Failed password sign-in")
            raise AppError(401, "INVALID_CREDENTIALS", WRONG_LOGIN)

        if user.role.name != ADMIN:
            return await signed_in(db, request, response, user, "password")

        # Admins: the password was right; now prove it's them with a code.
        code = await create_otp(db, user, "second_step")  # 429 if one was sent under a minute ago
        await send_otp_email(user, code, purpose="second_step")  # if this fails (503), nothing is saved
        await db.commit()
        return {
            "message": f"Password correct. We emailed a 6-digit code to {mask_email(user.email)}.",
            "otp_required": True,
            "otp_expires_in_minutes": config.OTP_MINUTES,
            "next_step": "POST /auth/login/verify with your work email and the code",
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "checking your password", exc) from exc


class SecondStepIn(CodeIn):
    # Which first step came before the code: the password, or Google (routes/auth/google_auth.py).
    # Each has its own code, made only after that step succeeded, so this can't skip anything.
    step: Literal["password", "google"] = "password"


STEP_PURPOSE = {"password": "second_step", "google": "google_step"}


@router.post("/login/verify")
async def verify_second_step(body: SecondStepIn, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    try:
        user = await use_otp(db, await active_user(db, body.email), STEP_PURPOSE[body.step], body.otp)
        return await signed_in(db, request, response, user, f"{body.step}+code")
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "checking your code", exc) from exc


class ResendIn(EmailIn):
    step: Literal["password", "google"] = "password"


@router.post("/login/resend")
async def resend_second_step(body: ResendIn, request: Request, db: AsyncSession = Depends(get_db)):
    """A new code, but only while a sign-in is waiting for one: otherwise it would skip the first step."""
    try:
        await limit_auth(request, body.email)  # 429 after 5 tries per email / 20 per IP in 15 minutes
        purpose = STEP_PURPOSE[body.step]
        user = await active_user(db, body.email)
        if user is None or await get_pending_otp(db, user, purpose) is None:
            raise AppError(400, "SIGN_IN_NOT_STARTED", "Your sign-in timed out. Start again.")
        code = await create_otp(db, user, purpose)  # 429 if the last code was sent under a minute ago
        await send_otp_email(user, code, purpose=purpose)
        await db.commit()
        return {"message": f"We emailed a new code to {mask_email(user.email)}. The old code no longer works.",
                "otp_expires_in_minutes": config.OTP_MINUTES}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "sending a new code", exc) from exc


# ---------- 2. Just a code (not for admins) ----------


@router.post("/code")
async def send_sign_in_code(body: EmailIn, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        await limit_auth(request, body.email)  # 429 after 5 tries per email / 20 per IP in 15 minutes
        answer = {"message": CODE_SENT, "otp_expires_in_minutes": config.OTP_MINUTES}
        user = await active_user(db, body.email)
        if user is None or user.role.name == ADMIN or await seconds_until_resend(db, user, "signin"):
            return answer  # same answer: no hint about who has an account, or who is an admin
        code = await create_otp(db, user, "signin")
        await send_otp_email(user, code, purpose="signin")
        await db.commit()
        return answer
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "sending your sign-in code", exc) from exc


@router.post("/code/verify")
async def verify_sign_in_code(body: CodeIn, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    try:
        user = await active_user(db, body.email)
        if user is not None and user.role.name == ADMIN:
            user = None  # admins never have a signin code; fail like a wrong code
        user = await use_otp(db, user, "signin", body.otp)
        return await signed_in(db, request, response, user, "code")
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "checking your code", exc) from exc


# ---------- 3. Who am I, and signing out ----------


@router.get("/me")
async def me(request: Request, user: User = Depends(get_current_user)):
    return {"message": f"Hi, {user.full_name} from {user.company.name}", "user": user_info(user),
            "session": session_info(request.state.session)}


@router.post("/logout")
async def logout(response: Response, snip_session: str | None = Cookie(default=None, alias=COOKIE_NAME),
                 db: AsyncSession = Depends(get_db)):
    """Works even when the session has already ended: signing out can never fail."""
    try:
        await end_session(db, snip_session)
        await db.commit()
    except Exception as exc:
        raise await unexpected(db, "signing you out", exc) from exc
    clear_cookies(response)
    return {"message": "Signed out."}


@router.post("/logout-everywhere")
async def logout_everywhere(response: Response, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        await end_all_sessions(db, user.id)
        await db.commit()
    except Exception as exc:
        raise await unexpected(db, "signing you out everywhere", exc) from exc
    clear_cookies(response)
    log.info("User %s signed out everywhere", user.id)
    return {"message": "Signed out on every browser and device."}
