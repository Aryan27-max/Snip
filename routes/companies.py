"""Routes: register a company (with its first admin), check if a company exists, see your company."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import Company, User
from middleware.auth import get_current_user
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.validators import check_domain, check_full_name, check_username, mask_email
from services.magic_link import create_link, link_url
from services.mailer import send_invite_email
from services.users import ensure_new_user, new_invited_user, user_info

router = APIRouter(prefix="/companies", tags=["companies"])
log = get_logger("routes.companies")


# ---------- What the request body must look like ----------


class AdminIn(BaseModel):
    """The person registering the company. They become its admin."""

    full_name: str
    username: str
    personal_email: EmailStr

    @field_validator("full_name")
    @classmethod
    def valid_full_name(cls, value: str) -> str:
        return check_full_name(value)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str) -> str:
        return check_username(value)


class CompanyIn(BaseModel):
    name: str
    domain: str  # "oracle.com": company emails will end in @oracle.com
    admin: AdminIn

    @field_validator("name")
    @classmethod
    def clean_name(cls, name: str) -> str:
        name = " ".join(name.split())
        if not 2 <= len(name) <= 120:
            raise ValueError("must be 2-120 characters")
        return name

    @field_validator("domain")
    @classmethod
    def valid_domain(cls, value: str) -> str:
        return check_domain(value)


async def find_company(db: AsyncSession, name: str) -> Company | None:
    """The async 'check if company exists' call (name match ignores upper/lower case)."""
    return await db.scalar(select(Company).where(func.lower(Company.name) == name.lower()))


def company_info(company: Company) -> dict:
    return {
        "tenant_id": str(company.tenant_id),
        "name": company.name,
        "domain": company.domain,
        "created_at": company.created_at.isoformat() if company.created_at else None,
    }


# ---------- Routes ----------


@router.post("/register", status_code=201)
async def register_company(body: CompanyIn, db: AsyncSession = Depends(get_db)):
    """The initiator registers a company. That creates:
    1. the company, with a new tenant_id
    2. the initiator as its admin, INACTIVE for now
    3. an invite link emailed to the admin's personal email
    The admin opens the link, sets a password, and gets a company email like ag2045@oracle.com."""
    try:
        # 1. Everything must be new.
        if await find_company(db, body.name):
            raise AppError(409, "COMPANY_ALREADY_EXISTS", f"'{body.name}' is already registered.")
        if await db.scalar(select(Company.id).where(Company.domain == body.domain)):
            raise AppError(409, "DOMAIN_TAKEN", f"The domain '{body.domain}' already belongs to a company.")
        await ensure_new_user(db, body.admin.username, body.admin.personal_email)

        # 2. Save the company and its admin (not committed yet).
        company = Company(name=body.name, domain=body.domain)
        db.add(company)
        await db.flush()  # fills in id and tenant_id
        admin = await new_invited_user(
            db, company, "admin", body.admin.full_name, body.admin.username, body.admin.personal_email, invited_by=None
        )

        # 3. Email the activation link. If the email fails (503), nothing above is saved.
        token = await create_link(db, admin, "invite")
        await send_invite_email(admin, link_url("invite", token), invited_by=None)
        await db.commit()
        log.info("Company %r registered (tenant %s), admin %s invited", company.name, company.tenant_id, admin.username)

        return {
            "message": f"Company registered. We emailed an activation link to {mask_email(admin.personal_email)}.",
            "company": company_info(company),
            "admin": user_info(admin),
            "next_step": "Open the link in the email, set a password, then log in with your company email.",
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "registering the company", exc) from exc


@router.get("/me")
async def my_company(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Your company (tenant), with how many people are active and still invited."""
    try:
        counts = dict(
            (await db.execute(
                select(User.is_active, func.count()).where(User.company_id == user.company_id).group_by(User.is_active)
            )).all()
        )
        return {
            **company_info(user.company),
            "active_users": counts.get(True, 0),
            "pending_invites": counts.get(False, 0),
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "loading your company", exc) from exc


@router.get("/lookup")
async def lookup_by_email(email: str, db: AsyncSession = Depends(get_db)):
    """The sign-in page calls this as you type: "Workspace found from your email domain: Oracle".
    Only the domain part of the email is used. Nothing about the person is looked up."""
    try:
        if len(email) > 320:  # longer than any real email address
            raise AppError(400, "VALIDATION_ERROR", "email: is too long")
        domain = email.strip().lower().rpartition("@")[2]
        company = await db.scalar(select(Company).where(Company.domain == domain)) if domain else None
        if company is None:
            return {"found": False, "domain": domain}
        return {"found": True, "domain": company.domain, "name": company.name}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "looking up the workspace", exc) from exc


@router.get("/{name}/exists")
async def company_exists(name: str, db: AsyncSession = Depends(get_db)):
    try:
        return {"company": name, "exists": await find_company(db, name) is not None}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "checking the company name", exc) from exc
