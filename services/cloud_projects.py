"""Helpers for Snip Cloud projects (the oauth_clients table): ids, secrets, lookups, and the reply shape.

    client_id      snip_ + 24 hex characters, public (it travels in browser links)
    client secret  43 random URL-safe characters, shown ONCE; only its SHA-256 hash is stored
                   (plain SHA-256 is enough: 32 random bytes can't be guessed, unlike a password)
"""

import hashlib
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import OAuthClient, OAuthRedirectUri, ProjectMember, User
from middleware.errors import AppError


def new_client_id() -> str:
    return f"snip_{secrets.token_hex(12)}"


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_client_secret() -> tuple[str, str]:
    """Returns (secret to show once, hash to store)."""
    secret = secrets.token_urlsafe(32)
    return secret, hash_secret(secret)


async def get_project(db: AsyncSession, client_id: str, user: User) -> OAuthClient:
    """The project, if it belongs to the user's company. Another company's project answers
    the same 404 as a missing one, so nobody learns which client ids exist elsewhere."""
    project = await db.scalar(
        select(OAuthClient).where(OAuthClient.client_id == client_id, OAuthClient.company_id == user.company_id)
    )
    if not project:
        raise AppError(404, "PROJECT_NOT_FOUND", "No project with that client ID in your company.")
    return project


async def find_member_user(db: AsyncSession, email: str, user: User) -> User:
    """A project member must be an ACTIVE Snip user in the same company, found by their Snip (company) email."""
    member = await db.scalar(
        select(User).where(
            User.company_email == email.strip().lower(),
            User.company_id == user.company_id,
            User.is_active.is_(True),
        )
    )
    if not member:
        raise AppError(
            404, "USER_NOT_FOUND", f"No active Snip user in {user.company.name} has the email '{email.strip().lower()}'."
        )
    return member


async def project_info(db: AsyncSession, project: OAuthClient) -> dict:
    """What we send back about a project. Never the secret or its hash."""
    uris = (
        await db.scalars(select(OAuthRedirectUri).where(OAuthRedirectUri.oauth_client_id == project.id).order_by(OAuthRedirectUri.id))
    ).all()
    members = (
        await db.execute(
            select(ProjectMember, User)
            .join(User, User.id == ProjectMember.user_id)
            .where(ProjectMember.oauth_client_id == project.id)
            .order_by(ProjectMember.id)
        )
    ).all()
    creator = await db.scalar(select(User.full_name).where(User.id == project.created_by)) if project.created_by else None
    return {
        "client_id": project.client_id,
        "name": project.name,
        "created_by": creator,
        "created_at": project.created_at.isoformat() if project.created_at else None,
        "redirect_uris": [{"id": u.id, "uri": u.uri} for u in uris],
        "members": [
            {
                "id": m.id,
                "full_name": u.full_name,
                "email": u.company_email,
                "role": m.role,
                "added_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m, u in members
        ],
    }
