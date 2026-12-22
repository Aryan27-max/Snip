"""Routes: a company's first admin signs up (PRD v1.1, FR-T1, FR-T2, FR-A1).

    POST /auth/signup           company name, full name, work email, password
                                → company created from the email's domain, admin INACTIVE, 6-digit code emailed
    POST /auth/signup/verify    work email + code → admin active and signed in
    POST /auth/signup/resend    a new code (the old one stops working)

Why a code: anyone can type someone else's email. Only the owner of the inbox can read the code, so a
company is never created for an address nobody proved they own.

A sign-up nobody confirms doesn't block the domain forever: once its code has expired and no one in that
company is active, the next sign-up for the domain replaces it.
"""

import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy import delete, exists, select, text
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import Company, LoginOtp, MagicLink, User
from database.tenant import SYSTEM, find_owner, use_company_of, use_context
from middleware.auth import hash_password
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.validators import check_full_name, check_password_strength, mask_email
from services.notify.mailer import send_otp_email
from services.auth.otp import create_otp, use_otp
from services.auth.passwords import ensure_password_allowed
from services.rate_limit import limit_auth
from services.auth.sessions import session_info, start_session
from services.org.public_domains import email_domain, is_public_domain
from services.org.users import find_by_email, new_user, user_info

router = APIRouter(prefix="/auth", tags=["sign-up"])
log = get_logger("routes.auth.signup")

DOMAIN_TAKEN_MESSAGE = "Your company is already on Snip. Ask your admin to send you an invite."


class SignupIn(BaseModel):
    company_name: str
    full_name: str
    email: EmailStr  # the work email: its domain becomes the company's domain
    password: str
    confirm_password: str

    @field_validator("company_name")
    @classmethod
    def clean_company_name(cls, name: str) -> str:
        name = " ".join(name.split())
        if not 2 <= len(name) <= 120:
            raise ValueError("must be 2-120 characters")
        return name

    @field_validator("full_name")
    @classmethod
    def valid_full_name(cls, value: str) -> str:
        return check_full_name(value)

    @field_validator("email")
    @classmethod
    def work_email(cls, value: str) -> str:
        value = value.strip().lower()
        if is_public_domain(email_domain(value)):
            raise ValueError("use your work email: free addresses like gmail.com can't start a company")
        return value

    @field_validator("password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        return check_password_strength(value)


class CodeIn(BaseModel):
    email: EmailStr
    otp: str

    @field_validator("otp")
    @classmethod
    def six_digits(cls, otp: str) -> str:
        if not re.fullmatch(r"\d{6}", otp):
            raise ValueError("must be exactly 6 digits")
        return otp


class EmailIn(BaseModel):
    email: EmailStr


async def is_abandoned(db: AsyncSession, company: Company) -> bool:
    """True if nobody in the company is active and nothing they were sent can still be used:
    a sign-up (or an old registration) that was never confirmed."""
    now = datetime.now(timezone.utc)
    people = select(User.id).where(User.company_id == company.id)
    # A disabled person counts too: a company with history is never deleted by a new sign-up.
    anyone_active = await db.scalar(select(exists().where(
        User.company_id == company.id, User.is_active | User.disabled_at.is_not(None))))
    live_code = await db.scalar(select(exists().where(LoginOtp.user_id.in_(people), LoginOtp.expires_at > now)))
    live_link = await db.scalar(select(exists().where(
        MagicLink.user_id.in_(people), MagicLink.expires_at > now, MagicLink.used_at.is_(None), MagicLink.revoked_at.is_(None))))
    return not (anyone_active or live_code or live_link)


async def remove_company(db: AsyncSession, company: Company) -> None:
    """Deletes an abandoned company and its never-activated people (their codes and links cascade)."""
    await db.execute(delete(User).where(User.company_id == company.id))
    await db.delete(company)
    await db.flush()


async def pending_signup(db: AsyncSession, email: str) -> User:
    """The inactive first admin waiting for their code, or a generic 400 (we don't say why)."""
    user = await find_by_email(db, email)
    if (user is None or user.is_active or user.invited_by is not None or user.password_hash is None
            or user.disabled_at is not None):  # a disabled admin must not "confirm sign-up" their way back in
        raise AppError(400, "SIGNUP_NOT_FOUND", "No sign-up is waiting for this email. Please sign up again.")
    return user


@router.post("/signup", status_code=202)
async def signup(body: SignupIn, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        await limit_auth(request, body.email)  # 429 after 5 tries per email / 20 per IP in 15 minutes
        if body.password != body.confirm_password:
            raise AppError(400, "PASSWORDS_DONT_MATCH", "Password and confirm password are not the same.")
        await ensure_password_allowed(body.password, body.email, body.full_name, body.company_name)
        domain = email_domain(body.email)

        # 1. One company per domain. An abandoned, never-confirmed sign-up gives the domain back.
        #    (Looked at as "system" inside that company: nobody there is signed in.)
        if await use_company_of(db, "domain", domain, role=SYSTEM):
            company = await db.scalar(select(Company).where(Company.domain == domain))
            if not await is_abandoned(db, company):
                raise AppError(409, "DOMAIN_TAKEN", DOMAIN_TAKEN_MESSAGE)
            log.info("Replacing abandoned sign-up for %s", domain)
            await remove_company(db, company)
        if (await find_owner(db, "company_name", body.company_name))[0] is not None:
            raise AppError(409, "COMPANY_ALREADY_EXISTS", f"A company called '{body.company_name}' is already on Snip.")

        # 2. The company and its first admin, inactive until the code is typed. The password is hashed now.
        #    Its id is taken first, so the request can act inside the new company before it exists.
        company_id = await db.scalar(text("SELECT nextval(pg_get_serial_sequence('companies', 'id'))"))
        await use_context(db, company_id, None, SYSTEM)
        company = Company(id=company_id, name=body.company_name, domain=domain)
        db.add(company)
        await db.flush()  # fills in id and tenant_id
        admin = await new_user(db, company, "admin", body.full_name, body.email, invited_by=None,
                               password_hash=await hash_password(body.password))

        # 3. Email the code. If sending fails (503), nothing above is saved.
        code = await create_otp(db, admin, "signup")
        await send_otp_email(admin, code, purpose="signup")
        await db.commit()
        log.info("Sign-up started for company %r (tenant %s), admin user %s", company.name, company.tenant_id, admin.id)
        return {
            "message": f"We emailed a 6-digit code to {mask_email(admin.email)}. Type it to create {company.name}.",
            "otp_expires_in_minutes": config.OTP_MINUTES,
            "next_step": "POST /auth/signup/verify with your work email and the code",
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "signing you up", exc) from exc


@router.post("/signup/verify")
async def verify_signup(body: CodeIn, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    try:
        try:
            admin = await pending_signup(db, body.email)
        except AppError:
            admin = None  # fail like a wrong code: don't say whether a sign-up is waiting
        admin = await use_otp(db, admin, "signup", body.otp)  # 400 CODE_INVALID / 429 CODE_LOCKED; deletes it if right

        admin.is_active = True
        admin.activated_at = datetime.now(timezone.utc)
        row = await start_session(db, response, request, admin, "signup")  # commits, sets the cookies
        log.info("Sign-up confirmed: user %s is the admin of %r", admin.id, admin.company.name)
        return {
            "message": f"Welcome to Snip, {admin.full_name}. {admin.company.name} is ready.",
            "signed_in": True,
            "user": user_info(admin),
            "session": session_info(row),
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "checking your sign-up code", exc) from exc


@router.post("/signup/resend")
async def resend_signup_code(body: EmailIn, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        await limit_auth(request, body.email)  # 429 after 5 tries per email / 20 per IP in 15 minutes
        admin = await pending_signup(db, body.email)
        code = await create_otp(db, admin, "signup")  # 429 if the last code was sent under 60 seconds ago; the old one dies
        await send_otp_email(admin, code, purpose="signup")
        await db.commit()
        return {
            "message": f"We emailed a new code to {mask_email(admin.email)}. The old code no longer works.",
            "otp_expires_in_minutes": config.OTP_MINUTES,
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "sending a new sign-up code", exc) from exc
