"""Small helpers about users that several routes need."""

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Company, Role, User
from middleware.errors import AppError


def user_info(user: User) -> dict:
    """What we send back about a user. Never the password hash."""
    return {
        "id": user.id,
        "full_name": user.full_name,
        "username": user.username,
        "personal_email": user.personal_email,
        "company_email": user.company_email,  # null until the invite is accepted
        "role": user.role.name,
        "company": user.company.name,
        "tenant_id": str(user.company.tenant_id),
        "is_active": user.is_active,
    }


async def ensure_new_user(db: AsyncSession, username: str, personal_email: str) -> None:
    """Stops a new invite if the username or email is already used by anyone, in any company."""
    if await db.scalar(select(User.id).where(func.lower(User.username) == username.lower())):
        raise AppError(409, "USERNAME_TAKEN", f"The username '{username}' is already taken.")
    email = personal_email.lower()
    if await db.scalar(select(User.id).where(or_(User.personal_email == email, User.company_email == email))):
        raise AppError(409, "EMAIL_TAKEN", f"'{email}' already belongs to an account.")


async def get_role(db: AsyncSession, name: str) -> Role:
    return await db.scalar(select(Role).where(Role.name == name))


async def new_invited_user(
    db: AsyncSession, company: Company, role_name: str, full_name: str, username: str, personal_email: str,
    invited_by: User | None,
) -> User:
    """Creates an INACTIVE user: no password and no company email until they accept the invite."""
    user = User(
        company=company,
        role=await get_role(db, role_name),
        full_name=full_name,
        username=username,
        personal_email=personal_email.lower(),
        is_active=False,
        invited_by=invited_by.id if invited_by else None,
    )
    db.add(user)
    await db.flush()  # gives the user an id, needed for the invite link
    return user
