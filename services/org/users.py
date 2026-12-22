"""Small helpers about users that several routes need."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Company, Role, User
from database.tenant import find_owner, person_by
from middleware.errors import AppError
from middleware.permissions import sees_system_health
from services.org.public_domains import email_domain


def user_info(user: User) -> dict:
    """What we send back about a user. Never the password hash."""
    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "role": user.role.name,
        "company": user.company.name,
        "tenant_id": str(user.company.tenant_id),
        "is_active": user.is_active,
        "system_health": sees_system_health(user),  # may see System health (Phase 22): the admin menu shows it then
    }


async def find_by_email(db: AsyncSession, email: str) -> User | None:
    """BEFORE SIGN-IN ONLY: the person with this work email, and from now on this request acts as them
    (row-level security: database/tenant.py). None if there's no such account."""
    return await person_by(db, "email", email.strip().lower())


async def ensure_email_free(db: AsyncSession, email: str) -> None:
    """409 if any account, in any company, already has this email. Doesn't change who the request acts as."""
    _, user_id = await find_owner(db, "email", email.strip().lower())
    if user_id is not None:
        raise AppError(409, "EMAIL_TAKEN", "That email already belongs to an account.")


def ensure_company_domain(company: Company, email: str) -> None:
    """Invites go only to addresses on the company's own domain (PRD FR-T3)."""
    if email_domain(email) != company.domain:
        raise AppError(400, "WRONG_DOMAIN", f"Invite people with an @{company.domain} email address.")


async def get_role(db: AsyncSession, name: str) -> Role:
    return await db.scalar(select(Role).where(Role.name == name))


async def new_user(
    db: AsyncSession, company: Company, role_name: str, full_name: str, email: str, invited_by: User | None,
    password_hash: str | None = None,
) -> User:
    """Creates an INACTIVE user. Invited people get no password until they open their link; a company's
    first admin chooses one at sign-up and becomes active once they type the emailed code."""
    user = User(
        company=company,
        role=await get_role(db, role_name),
        full_name=full_name,
        email=email.strip().lower(),
        password_hash=password_hash,
        is_active=False,
        invited_by=invited_by.id if invited_by else None,
    )
    db.add(user)
    await db.flush()  # gives the user an id, needed for links and codes
    return user
