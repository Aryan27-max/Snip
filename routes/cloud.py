"""Routes: Snip Cloud, where a company registers apps that offer "Login with Snip".

Only admins and maintainers. Every project belongs to the caller's company (the tenant comes
from their token), and anyone allowed in can manage all of their company's projects.

    GET    /cloud/projects                                → the company's projects
    POST   /cloud/projects                                → make one; answers the client secret ONCE
    GET    /cloud/projects/{client_id}                    → one project: addresses and members
    DELETE /cloud/projects/{client_id}                    → delete it (its app can't sign anyone in again)
    POST   /cloud/projects/{client_id}/secret             → a new secret; the old one stops working at once
    POST   /cloud/projects/{client_id}/redirect-uris      → add an address Snip may send people back to
    DELETE /cloud/projects/{client_id}/redirect-uris/{id} → remove one (not the last)
    POST   /cloud/projects/{client_id}/members            → allow a Snip user in, tagged admin or viewer
    DELETE /cloud/projects/{client_id}/members/{id}       → take them off the allowlist

The secret is never stored, only its hash. Lose it → make a new one.
"""

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import OAuthClient, OAuthRedirectUri, ProjectMember, User
from middleware.auth import require_roles
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.validators import check_project_name, check_redirect_uri
from services.cloud_projects import (
    find_member_user,
    get_project,
    new_client_id,
    new_client_secret,
    project_info,
)

router = APIRouter(prefix="/cloud/projects", tags=["snip cloud"])
log = get_logger("routes.cloud")
cloud_access = require_roles("admin", "maintainer")

Tag = Literal["admin", "viewer"]


class MemberIn(BaseModel):
    email: str  # their Snip (company) email
    role: Tag = "viewer"


class ProjectIn(BaseModel):
    name: str
    redirect_uri: str
    member: MemberIn  # the primary member, the first person allowed to sign in

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        return check_project_name(value)

    @field_validator("redirect_uri")
    @classmethod
    def valid_redirect_uri(cls, value: str) -> str:
        return check_redirect_uri(value)


class RedirectUriIn(BaseModel):
    uri: str

    @field_validator("uri")
    @classmethod
    def valid_uri(cls, value: str) -> str:
        return check_redirect_uri(value)


# ---------- Projects ----------


@router.get("")
async def list_projects(user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)):
    try:
        members = select(func.count()).where(ProjectMember.oauth_client_id == OAuthClient.id).scalar_subquery()
        uris = select(func.count()).where(OAuthRedirectUri.oauth_client_id == OAuthClient.id).scalar_subquery()
        rows = (
            await db.execute(
                select(OAuthClient, members, uris)
                .where(OAuthClient.company_id == user.company_id)
                .order_by(OAuthClient.id)
            )
        ).all()
        return {
            "projects": [
                {
                    "client_id": p.client_id,
                    "name": p.name,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                    "members": n_members,
                    "redirect_uris": n_uris,
                }
                for p, n_members, n_uris in rows
            ]
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "listing your projects", exc) from exc


@router.post("", status_code=201)
async def create_project(body: ProjectIn, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)):
    try:
        taken = await db.scalar(
            select(OAuthClient.id).where(
                OAuthClient.company_id == user.company_id, func.lower(OAuthClient.name) == body.name.lower()
            )
        )
        if taken:
            raise AppError(409, "PROJECT_EXISTS", f"{user.company.name} already has a project called '{body.name}'.")
        member = await find_member_user(db, body.member.email, user)  # 404 before anything is saved

        secret, secret_hash = new_client_secret()
        project = OAuthClient(
            company_id=user.company_id,
            created_by=user.id,
            name=body.name,
            client_id=new_client_id(),
            client_secret_hash=secret_hash,
        )
        db.add(project)
        await db.flush()  # gives project.id for the two rows below
        db.add(OAuthRedirectUri(oauth_client_id=project.id, uri=body.redirect_uri))
        db.add(ProjectMember(oauth_client_id=project.id, user_id=member.id, role=body.member.role))
        await db.commit()
        await db.refresh(project)
        log.info("User %s made project %s (%s)", user.username, project.client_id, project.name)

        return {
            "message": f"Project '{project.name}' is ready. Copy the client secret now: it won't be shown again.",
            "client_secret": secret,
            "project": await project_info(db, project),
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "creating the project", exc) from exc


@router.get("/{client_id}")
async def get_one(client_id: str, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)):
    try:
        project = await get_project(db, client_id, user)
        return {"project": await project_info(db, project)}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "loading the project", exc) from exc


@router.delete("/{client_id}")
async def delete_project(client_id: str, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)):
    try:
        project = await get_project(db, client_id, user)
        name = project.name
        await db.delete(project)  # the database also deletes its addresses, members and codes (CASCADE)
        await db.commit()
        log.info("User %s deleted project %s (%s)", user.username, client_id, name)
        return {"message": f"Project '{name}' was deleted. Its app can no longer sign anyone in with Snip."}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "deleting the project", exc) from exc


@router.post("/{client_id}/secret")
async def new_secret(client_id: str, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)):
    try:
        project = await get_project(db, client_id, user)
        secret, project.client_secret_hash = new_client_secret()
        await db.commit()
        log.info("User %s made a new secret for project %s", user.username, client_id)
        return {
            "message": "New client secret made. The old one stopped working. Copy this one now: it won't be shown again.",
            "client_secret": secret,
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "making a new client secret", exc) from exc


# ---------- Redirect addresses ----------


@router.post("/{client_id}/redirect-uris", status_code=201)
async def add_redirect_uri(
    client_id: str, body: RedirectUriIn, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)
):
    try:
        project = await get_project(db, client_id, user)
        exists = await db.scalar(
            select(OAuthRedirectUri.id).where(OAuthRedirectUri.oauth_client_id == project.id, OAuthRedirectUri.uri == body.uri)
        )
        if exists:
            raise AppError(409, "REDIRECT_URI_EXISTS", "That address is already on this project.")
        db.add(OAuthRedirectUri(oauth_client_id=project.id, uri=body.uri))
        await db.commit()
        log.info("User %s added a redirect address to project %s", user.username, client_id)
        return {"message": "Address added.", "project": await project_info(db, project)}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "adding the address", exc) from exc


@router.delete("/{client_id}/redirect-uris/{uri_id}")
async def remove_redirect_uri(
    client_id: str, uri_id: int, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)
):
    try:
        project = await get_project(db, client_id, user)
        row = await db.scalar(
            select(OAuthRedirectUri).where(OAuthRedirectUri.id == uri_id, OAuthRedirectUri.oauth_client_id == project.id)
        )
        if not row:
            raise AppError(404, "REDIRECT_URI_NOT_FOUND", "That address isn't on this project.")
        count = await db.scalar(select(func.count()).where(OAuthRedirectUri.oauth_client_id == project.id))
        if count <= 1:
            raise AppError(400, "LAST_REDIRECT_URI", "A project needs at least one address. Add the new one first.")
        await db.delete(row)
        await db.commit()
        log.info("User %s removed a redirect address from project %s", user.username, client_id)
        return {"message": "Address removed.", "project": await project_info(db, project)}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "removing the address", exc) from exc


# ---------- Members (the allowlist) ----------


@router.post("/{client_id}/members", status_code=201)
async def add_member(client_id: str, body: MemberIn, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)):
    try:
        project = await get_project(db, client_id, user)
        member = await find_member_user(db, body.email, user)
        exists = await db.scalar(
            select(ProjectMember.id).where(ProjectMember.oauth_client_id == project.id, ProjectMember.user_id == member.id)
        )
        if exists:
            raise AppError(409, "ALREADY_MEMBER", f"{member.full_name} is already on this project.")
        db.add(ProjectMember(oauth_client_id=project.id, user_id=member.id, role=body.role))
        await db.commit()
        log.info("User %s added user %s to project %s as %s", user.username, member.username, client_id, body.role)
        return {"message": f"{member.full_name} can now sign in as {body.role}.", "project": await project_info(db, project)}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "adding the member", exc) from exc


@router.delete("/{client_id}/members/{member_id}")
async def remove_member(
    client_id: str, member_id: int, user: User = Depends(cloud_access), db: AsyncSession = Depends(get_db)
):
    try:
        project = await get_project(db, client_id, user)
        row = await db.scalar(
            select(ProjectMember).where(ProjectMember.id == member_id, ProjectMember.oauth_client_id == project.id)
        )
        if not row:
            raise AppError(404, "MEMBER_NOT_FOUND", "That person isn't on this project.")
        await db.delete(row)
        await db.commit()
        log.info("User %s removed member %s from project %s", user.username, member_id, client_id)
        return {"message": "Removed. They can no longer sign in to this app.", "project": await project_info(db, project)}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "removing the member", exc) from exc
