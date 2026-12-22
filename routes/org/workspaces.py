"""Routes: workspaces, and who is in them (PRD v1.1 FR-W1–W3; migration 0012).

    GET    /workspaces                         → coordinators: every workspace in the company; others: theirs
    GET    /workspaces/people                  → who a coordinator could add (the company, minus admins)
    POST   /workspaces                         → {name, description, members: [{user_id, role}]}  coordinators
    GET    /workspaces/{id}                    → one workspace and its people
    PATCH  /workspaces/{id}                    → {name, description}                             its coordinators
    POST   /workspaces/{id}/archive            → read-only from now on; hidden from the main list  its coordinators
    POST   /workspaces/{id}/restore            → live again                                       its coordinators
    POST   /workspaces/{id}/take-over          → a coordinator adds themself to a workspace with no coordinator
    POST   /workspaces/{id}/members            → {user_id, role}                                  its coordinators
    PATCH  /workspaces/{id}/members/{user_id}  → {role}: member ↔ viewer                          its coordinators
    DELETE /workspaces/{id}/members/{user_id}  → take someone out                                 its coordinators

Roles inside a workspace: coordinator, member or viewer, never above the person's company role (a company
Viewer is only ever a viewer). Admins use the admin console and aren't put in workspaces (PRD section 02).
The person who creates a workspace becomes its coordinator. Coordinators aren't removed or demoted here: that
happens when an admin changes their company role (routes/org/users.py keeps workspace roles within it).

A workspace someone can't see answers 404, the same as one that doesn't exist, so ids reveal nothing. Postgres
row-level security (migration 0012) enforces the same rules again underneath.
"""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.db import get_db
from database.models import Link, User, Workspace, WorkspaceMember
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import ADMIN, COORDINATOR, MEMBER, VIEWER, Action, require
from routes.validators import check_workspace_name

router = APIRouter(prefix="/workspaces", tags=["workspaces"])
log = get_logger("routes.org.workspaces")
anyone_in_workspaces = require(Action.SEE_WORKSPACES)  # coordinators, members, viewers
coordinators_only = require(Action.CREATE_WORKSPACE)

WorkspaceRole = Literal["coordinator", "member", "viewer"]
# The roles a person may have in a workspace, from their company role.
ROLE_CHOICES: dict[str, tuple[str, ...]] = {
    COORDINATOR: (COORDINATOR, MEMBER, VIEWER),
    MEMBER: (MEMBER, VIEWER),
    VIEWER: (VIEWER,),
    ADMIN: (),
}
DESCRIPTION_MAX = 300


def clean_description(value: str | None) -> str | None:
    value = (value or "").strip()
    if len(value) > DESCRIPTION_MAX:
        raise ValueError(f"must be {DESCRIPTION_MAX} characters or fewer")
    return value or None


class MemberIn(BaseModel):
    user_id: int
    role: WorkspaceRole = MEMBER


class WorkspaceIn(BaseModel):
    name: str
    description: str | None = None
    members: list[MemberIn] = Field(default_factory=list, max_length=200)  # the people to add besides yourself

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        return check_workspace_name(value)

    @field_validator("description")
    @classmethod
    def valid_description(cls, value: str | None) -> str | None:
        return clean_description(value)


class WorkspaceEditIn(BaseModel):
    """Only what's sent changes. An empty description clears it."""

    name: str | None = None
    description: str | None = None

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str | None) -> str | None:
        return None if value is None else check_workspace_name(value)

    @field_validator("description")
    @classmethod
    def valid_description(cls, value: str | None) -> str | None:
        return None if value is None else clean_description(value) or ""


class RoleIn(BaseModel):
    role: WorkspaceRole


# ---------- Helpers ----------


def status_of(user: User) -> str:
    if user.disabled_at is not None:
        return "disabled"
    return "active" if user.is_active else "invited"


def ensure_can_be(person: User, role: str) -> None:
    """Only active people of the company, never admins, never above their company role (PRD FR-W2)."""
    company_role = person.role.name
    if company_role == ADMIN:
        raise AppError(400, "ADMIN_NOT_IN_WORKSPACES", f"{person.full_name} is an admin: admins use the admin console, not workspaces.")
    if status_of(person) != "active":
        why = "is disabled" if status_of(person) == "disabled" else "hasn't accepted their invite yet"
        raise AppError(409, "USER_NOT_ACTIVE", f"{person.full_name} {why}. Only active people can be added.")
    if role not in ROLE_CHOICES[company_role]:
        raise AppError(400, "ROLE_TOO_HIGH",
                       f"{person.full_name} is a {company_role} in the company, so they can't be a {role} here.")


async def get_person(db: AsyncSession, user_id: int) -> User:
    # Row-level security shows only the caller's company: someone from another company is simply not found.
    person = await db.scalar(select(User).where(User.id == user_id))
    if person is None:
        raise AppError(404, "USER_NOT_FOUND", "There's no such person in your company.")
    return person


async def get_workspace(db: AsyncSession, workspace_id: int) -> Workspace:
    """The workspace with its people, or 404 if it doesn't exist OR the caller can't see it."""
    workspace = await db.scalar(
        select(Workspace).where(Workspace.id == workspace_id)
        .options(selectinload(Workspace.members).selectinload(WorkspaceMember.user).selectinload(User.role))
    )
    if workspace is None:
        raise AppError(404, "WORKSPACE_NOT_FOUND", "There's no such workspace, or you're not in it.")
    return workspace


def role_in(workspace: Workspace, user: User) -> str | None:
    return next((m.role for m in workspace.members if m.user_id == user.id), None)


def runs(workspace: Workspace, user: User) -> bool:
    """Its coordinators manage a workspace: coordinator in the company AND in this workspace."""
    return user.role.name == COORDINATOR and role_in(workspace, user) == COORDINATOR


def ensure_runs(workspace: Workspace, user: User, *, live: bool = True) -> None:
    if not runs(workspace, user):
        raise AppError(403, "NOT_WORKSPACE_COORDINATOR", "Only this workspace's coordinators can do this.")
    if live and workspace.archived_at is not None:
        raise AppError(409, "WORKSPACE_ARCHIVED", "This workspace is archived. Restore it first.")


async def ensure_name_free(db: AsyncSession, name: str, but: int | None = None) -> None:
    """Coordinators see every workspace of the company, so this check sees them all."""
    query = select(Workspace.id).where(func.lower(Workspace.name) == name.lower(), Workspace.archived_at.is_(None))
    if but is not None:
        query = query.where(Workspace.id != but)
    if await db.scalar(query) is not None:
        raise AppError(409, "WORKSPACE_NAME_TAKEN", f"There's already a workspace called '{name}'.")


async def link_counts(db: AsyncSession) -> dict[int, int]:
    """Live links per workspace (Trash not counted). Row-level security counts only what the caller may see."""
    rows = await db.execute(select(Link.workspace_id, func.count()).where(Link.deleted_at.is_(None)).group_by(Link.workspace_id))
    return dict(rows.all())


def summary(workspace: Workspace, me: User, links: int = 0) -> dict:
    coordinators = sorted(m.user.full_name for m in workspace.members if m.role == COORDINATOR)
    return {
        "id": workspace.id,
        "name": workspace.name,
        "description": workspace.description,
        "created_at": workspace.created_at.isoformat(),
        "archived_at": workspace.archived_at.isoformat() if workspace.archived_at else None,
        "people": len(workspace.members),
        "links": links,
        "coordinators": coordinators,
        "my_role": role_in(workspace, me),
        "can_manage": runs(workspace, me),
        # A coordinator may take over a workspace that lost all its coordinators (POST /take-over).
        "can_take_over": me.role.name == COORDINATOR and not coordinators and workspace.archived_at is None,
    }


def details(workspace: Workspace, me: User, added_by: dict[int, str], links: int) -> dict:
    order = {COORDINATOR: 0, MEMBER: 1, VIEWER: 2}
    people = sorted(workspace.members, key=lambda m: (order[m.role], m.user.full_name.lower()))
    return {
        **summary(workspace, me, links),
        "members": [
            {
                "user_id": m.user_id,
                "full_name": m.user.full_name,
                "email": m.user.email,
                "company_role": m.user.role.name,
                "role": m.role,
                "status": status_of(m.user),
                "added_at": m.added_at.isoformat(),
                "added_by": added_by.get(m.added_by) if m.added_by else None,
                "you": m.user_id == me.id,
                "role_choices": list(ROLE_CHOICES[m.user.role.name]) if m.role != COORDINATOR else [],
            }
            for m in people
        ],
    }


async def names_of(db: AsyncSession, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.full_name).where(User.id.in_(ids)))
    return dict(rows.all())


async def show(db: AsyncSession, workspace_id: int, me: User) -> dict:
    db.expire_all()  # read it again, with the changes just made
    workspace = await get_workspace(db, workspace_id)
    added_by = await names_of(db, {m.added_by for m in workspace.members if m.added_by})
    return details(workspace, me, added_by, (await link_counts(db)).get(workspace.id, 0))


# ---------- Workspaces ----------


@router.get("")
async def list_workspaces(me: User = Depends(anyone_in_workspaces), db: AsyncSession = Depends(get_db)):
    """Row-level security already limits the rows: coordinators get all, others only theirs (PRD FR-W3)."""
    try:
        workspaces = (await db.scalars(
            select(Workspace).order_by(Workspace.archived_at.is_not(None), func.lower(Workspace.name))
            .options(selectinload(Workspace.members).selectinload(WorkspaceMember.user))
        )).all()
        counts = await link_counts(db)
        return {
            "workspaces": [summary(w, me, counts.get(w.id, 0)) for w in workspaces],
            "company_workspaces": me.role.name == COORDINATOR,  # true: the list is the whole company's
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "listing workspaces", exc) from exc


@router.get("/people")
async def people_to_add(me: User = Depends(coordinators_only), db: AsyncSession = Depends(get_db)):
    """Everyone in the company a workspace could take, with the roles each may have there. Admins are left out;
    invited and disabled people are listed with their status so the page can say why they can't be picked."""
    try:
        users = (await db.scalars(select(User).options(selectinload(User.role)).order_by(func.lower(User.full_name)))).all()
        return {
            "people": [
                {
                    "user_id": u.id,
                    "full_name": u.full_name,
                    "email": u.email,
                    "company_role": u.role.name,
                    "status": status_of(u),
                    "role_choices": list(ROLE_CHOICES[u.role.name]),
                    "you": u.id == me.id,
                }
                for u in users
                if u.role.name != ADMIN
            ]
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "listing people", exc) from exc


@router.post("", status_code=201)
async def create_workspace(body: WorkspaceIn, me: User = Depends(coordinators_only), db: AsyncSession = Depends(get_db)):
    try:
        await ensure_name_free(db, body.name)
        chosen: dict[int, str] = {}
        for item in body.members:
            if item.user_id == me.id:
                continue  # the creator is its coordinator anyway
            if item.user_id in chosen:
                raise AppError(400, "DUPLICATE_MEMBER", "Each person can be added once.")
            ensure_can_be(await get_person(db, item.user_id), item.role)
            chosen[item.user_id] = item.role

        workspace = Workspace(name=body.name, description=body.description, created_by=me.id)
        db.add(workspace)
        await db.flush()
        # The creator first, on their own: the next rows are allowed BECAUSE they now coordinate it.
        db.add(WorkspaceMember(workspace_id=workspace.id, user_id=me.id, role=COORDINATOR, added_by=me.id))
        await db.flush()
        db.add_all(WorkspaceMember(workspace_id=workspace.id, user_id=uid, role=role, added_by=me.id) for uid, role in chosen.items())
        await db.commit()
        log.info("User %s created workspace %s with %d other people", me.id, workspace.id, len(chosen))
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "creating the workspace", exc) from exc


@router.get("/{workspace_id}")
async def get_one(workspace_id: int, me: User = Depends(anyone_in_workspaces), db: AsyncSession = Depends(get_db)):
    try:
        return await show(db, workspace_id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "loading the workspace", exc) from exc


@router.patch("/{workspace_id}")
async def edit_workspace(workspace_id: int, body: WorkspaceEditIn, me: User = Depends(coordinators_only),
                         db: AsyncSession = Depends(get_db)):
    try:
        workspace = await get_workspace(db, workspace_id)
        ensure_runs(workspace, me)
        if body.name is not None and body.name != workspace.name:
            await ensure_name_free(db, body.name, but=workspace.id)
            workspace.name = body.name
        if body.description is not None:
            workspace.description = body.description or None
        await db.commit()
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "saving the workspace", exc) from exc


@router.post("/{workspace_id}/archive")
async def archive(workspace_id: int, me: User = Depends(coordinators_only), db: AsyncSession = Depends(get_db)):
    try:
        workspace = await get_workspace(db, workspace_id)
        ensure_runs(workspace, me)
        workspace.archived_at, workspace.archived_by = datetime.now(timezone.utc), me.id
        await db.commit()
        log.info("User %s archived workspace %s", me.id, workspace.id)
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "archiving the workspace", exc) from exc


@router.post("/{workspace_id}/restore")
async def restore(workspace_id: int, me: User = Depends(coordinators_only), db: AsyncSession = Depends(get_db)):
    try:
        workspace = await get_workspace(db, workspace_id)
        ensure_runs(workspace, me, live=False)
        if workspace.archived_at is None:
            raise AppError(409, "WORKSPACE_NOT_ARCHIVED", "This workspace isn't archived.")
        await ensure_name_free(db, workspace.name, but=workspace.id)  # a live one may have taken the name meanwhile
        workspace.archived_at = workspace.archived_by = None
        await db.commit()
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "restoring the workspace", exc) from exc


@router.post("/{workspace_id}/take-over")
async def take_over(workspace_id: int, me: User = Depends(coordinators_only), db: AsyncSession = Depends(get_db)):
    """When an admin changes a coordinator's company role, their workspaces can be left with no coordinator.
    Any coordinator of the company may then step in, and only then."""
    try:
        workspace = await get_workspace(db, workspace_id)
        if any(m.role == COORDINATOR for m in workspace.members):
            raise AppError(409, "WORKSPACE_HAS_COORDINATOR", "This workspace already has a coordinator. Ask them to add you.")
        if workspace.archived_at is not None:
            raise AppError(409, "WORKSPACE_ARCHIVED", "This workspace is archived.")
        mine = next((m for m in workspace.members if m.user_id == me.id), None)
        if mine is not None:  # already in it as a member or viewer: step up
            await db.delete(mine)
            await db.flush()
        db.add(WorkspaceMember(workspace_id=workspace.id, user_id=me.id, role=COORDINATOR, added_by=me.id))
        await db.commit()
        log.info("User %s took over workspace %s", me.id, workspace.id)
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "taking over the workspace", exc) from exc


# ---------- People in a workspace ----------


@router.post("/{workspace_id}/members", status_code=201)
async def add_member(workspace_id: int, body: MemberIn, me: User = Depends(coordinators_only), db: AsyncSession = Depends(get_db)):
    try:
        workspace = await get_workspace(db, workspace_id)
        ensure_runs(workspace, me)
        person = await get_person(db, body.user_id)
        if role_in(workspace, person) is not None:
            raise AppError(409, "ALREADY_IN_WORKSPACE", f"{person.full_name} is already in this workspace.")
        ensure_can_be(person, body.role)
        db.add(WorkspaceMember(workspace_id=workspace.id, user_id=person.id, role=body.role, added_by=me.id))
        await db.commit()
        log.info("User %s added user %s to workspace %s as %s", me.id, person.id, workspace.id, body.role)
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "adding the person", exc) from exc


def member_of(workspace: Workspace, user_id: int) -> WorkspaceMember:
    member = next((m for m in workspace.members if m.user_id == user_id), None)
    if member is None:
        raise AppError(404, "NOT_IN_WORKSPACE", "That person isn't in this workspace.")
    if member.role == COORDINATOR:
        raise AppError(409, "COORDINATOR_FIXED",
                       "Coordinators stay in their workspaces. An admin changes this by changing their company role.")
    return member


@router.patch("/{workspace_id}/members/{user_id}")
async def change_member_role(workspace_id: int, user_id: int, body: RoleIn, me: User = Depends(coordinators_only),
                             db: AsyncSession = Depends(get_db)):
    try:
        workspace = await get_workspace(db, workspace_id)
        ensure_runs(workspace, me)
        member = member_of(workspace, user_id)
        if body.role not in ROLE_CHOICES[member.user.role.name]:
            raise AppError(400, "ROLE_TOO_HIGH",
                           f"{member.user.full_name} is a {member.user.role.name} in the company, so they can't be a {body.role} here.")
        member.role = body.role
        await db.commit()
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "changing the role", exc) from exc


@router.delete("/{workspace_id}/members/{user_id}")
async def remove_member(workspace_id: int, user_id: int, me: User = Depends(coordinators_only), db: AsyncSession = Depends(get_db)):
    try:
        workspace = await get_workspace(db, workspace_id)
        ensure_runs(workspace, me)
        await db.delete(member_of(workspace, user_id))
        await db.commit()
        log.info("User %s removed user %s from workspace %s", me.id, user_id, workspace.id)
        return await show(db, workspace.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "removing the person", exc) from exc
