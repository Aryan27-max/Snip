"""Routes: see your company, find a company from an email domain, check a name.

Companies are created by the first admin's sign-up: see routes/auth/signup.py."""

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import Company, User
from database.tenant import use_company_of
from middleware.auth import get_current_user
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger

router = APIRouter(prefix="/companies", tags=["companies"])
log = get_logger("routes.org.companies")


async def find_company(db: AsyncSession, name: str) -> Company | None:
    """The async 'check if company exists' call (name match ignores upper/lower case).
    Public: it looks inside that company only to read its own row (row-level security)."""
    if await use_company_of(db, "company_name", name) is None:
        return None
    return await db.scalar(select(Company).where(func.lower(Company.name) == name.lower()))


def company_info(company: Company) -> dict:
    return {
        "tenant_id": str(company.tenant_id),
        "name": company.name,
        "domain": company.domain,
        "created_at": company.created_at.isoformat() if company.created_at else None,
    }


# ---------- Routes ----------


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
        found = domain and await use_company_of(db, "domain", domain)  # look inside that company only
        company = await db.scalar(select(Company).where(Company.domain == domain)) if found else None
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
