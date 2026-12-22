"""Routes: short links (PRD v1.1 FR-L1–L5; migration 0013).

    GET    /links                 → the links you can see. ?workspace_id= &view=all|mine|owner_disabled|trash
                                    &q= (code, title, destination) &tag= &sort=newest|oldest|title &limit= &offset=
    GET    /links/alias-check     → ?alias= &workspace_id=  is this custom code free and allowed for you?
    POST   /links                 → {workspace_id, destination, alias?, title?, tags?}         coordinators, members
    GET    /links/{id}            → one link, what you may do with it, and its history (owner and coordinators)
    PATCH  /links/{id}            → {destination?, title?, tags?}   the code never changes (FR-L3)
    POST   /links/{id}/owner      → {user_id}  hand it to someone else in the workspace       its coordinators
    DELETE /links/{id}            → to Trash: it stops redirecting at once (FR-L5)
    POST   /links/{id}/restore    → back from Trash, within TRASH_DAYS (30)

Stats, CSV files and alerts are in routes/links/link_stats.py; sharing one link with a Viewer in
routes/links/link_sharing.py (Phase 10).

Who may change a link: the workspace's coordinators any link, its members only their own (the PRD's "own
links only"), viewers none. Nothing changes in an archived workspace. A link someone can't see answers 404,
the same as one that doesn't exist. Postgres row-level security enforces the same rules again underneath,
and the app's database role can't UPDATE the code column at all.

Every change is written to link_events with who made it; the link's owner and the workspace's coordinators
can read that history. After a change that the public redirect can see (a new code, a new destination, Trash,
restore) is committed, the redirect's cache forgets that code, so the very next click is right (AC8).
"""

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

import config
from database.db import get_db
from database.models import Link, LinkAlert, LinkEvent, LinkShare, User, Workspace, WorkspaceMember
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import COORDINATOR, MEMBER, Action, can, require
from services.links.links import (
    check_alias,
    check_destination,
    clean_tags,
    clean_title,
    link_label,
    new_code,
    short_url,
)
from services import idempotency, rate_limit
from services.messaging import delayed, outbox
from services.messaging.events import Event
from services.links.redirects import forget
from services.links.stats import clicks_since

router = APIRouter(prefix="/links", tags=["links"])
log = get_logger("routes.links.links")
can_see_links = require(Action.SEE_LINKS)  # coordinators, members, viewers
can_create = require(Action.CREATE_LINK)  # coordinators, members

View = Literal["all", "mine", "owner_disabled", "trash"]
Sort = Literal["newest", "oldest", "title"]


class LinkIn(BaseModel):
    workspace_id: int
    destination: str
    alias: str | None = None  # empty → a random 7-character code
    title: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=20)


class LinkEditIn(BaseModel):
    """Only what's sent changes."""

    destination: str | None = None
    title: str | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class OwnerIn(BaseModel):
    user_id: int


# ---------- Who may do what ----------


async def my_workspace_roles(db: AsyncSession, me: User) -> dict[int, str]:
    rows = await db.execute(select(WorkspaceMember.workspace_id, WorkspaceMember.role).where(WorkspaceMember.user_id == me.id))
    return dict(rows.all())


def may_change(link: Link, me: User, role_here: str | None) -> bool:
    """Coordinators of the workspace: any link. Members of it: their own. Never in an archived workspace."""
    if link.workspace is None or link.workspace.archived_at is not None:  # None: seen through a share only
        return False
    return role_here == COORDINATOR or (role_here == MEMBER and link.owner_id == me.id)


def erase_at(link: Link) -> datetime | None:
    return link.deleted_at + timedelta(days=config.TRASH_DAYS) if link.deleted_at else None


def person(user: User | None, me: User) -> dict | None:
    if user is None:
        return None
    status = "disabled" if user.disabled_at else "active" if user.is_active else "invited"
    return {"id": user.id, "full_name": user.full_name, "status": status, "you": user.id == me.id}


def may_share(link: Link, me: User, role_here: str | None) -> bool:
    """Option B (FR-S1): the workspace's coordinators any link, its members their own; live links only."""
    return may_change(link, me, role_here) and link.deleted_at is None


def workspace_of(link: Link, shared_names: dict[int, str] | None = None) -> dict:
    """The link's workspace. Someone who sees the link only through a share can't read the workspace itself
    (row-level security), only its name (migration 0015's snip_shared_workspace)."""
    if link.workspace is not None:
        return {"id": link.workspace_id, "name": link.workspace.name, "archived": link.workspace.archived_at is not None}
    return {"id": link.workspace_id, "name": (shared_names or {}).get(link.workspace_id), "archived": False}


async def shared_workspace_names(db: AsyncSession, links: list[Link]) -> dict[int, str]:
    hidden = {link.workspace_id for link in links if link.workspace is None}
    return {ws: await db.scalar(select(func.snip_shared_workspace(ws))) for ws in hidden}


def link_info(link: Link, me: User, roles: dict[int, str], names: dict[int, str],
              shared_names: dict[int, str] | None = None) -> dict:
    role_here = roles.get(link.workspace_id)
    changeable = may_change(link, me, role_here)
    gone = erase_at(link)
    return {
        "id": link.id,
        "code": link.code,
        "short_url": short_url(link.code),
        "destination": link.destination,
        "title": link.title,
        "tags": link.tags,
        "owner": person(link.owner, me),
        "workspace": workspace_of(link, shared_names),
        "created_at": link.created_at.isoformat(),
        "updated_at": link.updated_at.isoformat() if link.updated_at else None,
        "updated_by": names.get(link.updated_by) if link.updated_by else None,
        "deleted_at": link.deleted_at.isoformat() if link.deleted_at else None,
        "deleted_by": names.get(link.deleted_by) if link.deleted_by else None,
        "erase_at": gone.isoformat() if gone else None,
        "my_role": role_here,
        "can_edit": changeable and link.deleted_at is None,
        "can_restore": changeable and link.deleted_at is not None,
        "can_change_owner": role_here == COORDINATOR and may_change(link, me, role_here) and link.deleted_at is None,
        "can_share": may_share(link, me, role_here),
    }


async def names_of(db: AsyncSession, links: list[Link]) -> dict[int, str]:
    ids = {i for link in links for i in (link.updated_by, link.deleted_by) if i}
    if not ids:
        return {}
    return dict((await db.execute(select(User.id, User.full_name).where(User.id.in_(ids)))).all())


async def get_link(db: AsyncSession, link_id: int) -> Link:
    """The link, or 404 if it doesn't exist OR the caller can't see it (row-level security hides it)."""
    link = await db.scalar(
        select(Link).where(Link.id == link_id).options(selectinload(Link.owner), selectinload(Link.workspace))
        .execution_options(populate_existing=True)  # read it fresh, with any change just made
    )
    if link is None:
        raise AppError(404, "LINK_NOT_FOUND", "There's no such link, or you can't see it.")
    return link


def ensure_changeable(link: Link, me: User, roles: dict[int, str]) -> None:
    if link.workspace.archived_at is not None:
        raise AppError(409, "WORKSPACE_ARCHIVED", "This link's workspace is archived, so its links can't change.")
    if not may_change(link, me, roles.get(link.workspace_id)):
        if roles.get(link.workspace_id) == MEMBER:
            raise AppError(403, "NOT_LINK_OWNER", "You can only change links you created. Ask a coordinator of this workspace.")
        raise AppError(403, "CANT_CHANGE_LINK", "Only this workspace's coordinators and the link's owner can change it.")


# Every change to a link is one row in its history (link_events) and, in the same transaction, one event in the
# outbox for whoever listens: in-app notifications and the audit log (Phase 20, services/messaging/outbox.py, FR-MQ6).
LINK_EVENTS = {"created": "link.created", "edited": "link.updated", "owner_changed": "link.updated",
               "trashed": "link.deleted", "restored": "link.restored", "shared": "link.shared", "unshared": "link.unshared"}


def label(link: Link) -> str:
    return link_label(link.code, link.title)


async def record(db: AsyncSession, link: Link, me: User, action: str, detail: dict | None = None, **extra) -> Event:
    """Adds the change to the link's history and its event to the outbox: both commit with the change itself.
    extra: more for the event's payload, e.g. who the link was shared with."""
    db.add(LinkEvent(link_id=link.id, user_id=me.id, action=action, detail=detail or {}))
    return await outbox.emit(db, LINK_EVENTS[action], me.company_id, {
        "actor_id": me.id, "actor_name": me.full_name, "target": f"link:{link.id}", "link_id": link.id,
        "code": link.code, "label": label(link), "owner_id": link.owner_id, "workspace_id": link.workspace_id,
        "action": action, "detail": detail or {}, **extra,
    })


async def show(db: AsyncSession, link_id: int, me: User) -> dict:
    link = await get_link(db, link_id)
    roles = await my_workspace_roles(db, me)
    info = link_info(link, me, roles, await names_of(db, [link]), await shared_workspace_names(db, [link]))
    through_share = link.workspace is None or (me.role.name != COORDINATOR and link.workspace_id not in roles)
    manages = link.owner_id == me.id or roles.get(link.workspace_id) == COORDINATOR
    # Row-level security returns a link's shares to its owner and coordinators, and to a Viewer their own one.
    shares = (await db.scalars(
        select(LinkShare).where(LinkShare.link_id == link.id).order_by(LinkShare.expires_at.desc())
        .options(selectinload(LinkShare.user), selectinload(LinkShare.sharer))
    )).all()
    # Limit alerts of the last day: only the workspace's coordinators can read them.
    alerts = (await db.scalars(
        select(LinkAlert).where(LinkAlert.link_id == link.id, LinkAlert.created_at >= datetime.now(timezone.utc) - timedelta(days=1))
        .order_by(LinkAlert.window_start.desc()).limit(20)
    )).all()
    # Row-level security returns history only to the owner and the workspace's coordinators.
    events = (await db.scalars(
        select(LinkEvent).where(LinkEvent.link_id == link.id).order_by(LinkEvent.at.desc(), LinkEvent.id.desc())
        .options(selectinload(LinkEvent.user)).limit(50)
    )).all()
    people = await db.scalar(select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id == link.workspace_id))
    return {
        **info,
        "history": [
            {"action": e.action, "detail": e.detail, "at": e.at.isoformat(), "by": e.user.full_name if e.user else None}
            for e in events
        ],
        "history_visible": manages,
        # Who can see this link: the workspace (Option A) and single-link shares (Option B, FR-S5).
        "visible_to": None if through_share else {"workspace": link.workspace.name, "people": people},
        "access": "share" if through_share else "workspace",
        "shares": [share_info(share) for share in shares] if (manages or through_share) else [],
        "alerts": [{"at": a.window_start.isoformat(), "limit": rate_limit_per_code()} for a in alerts],
        "clicks_30d": (await clicks_since(db, [link.id])).get(link.id, 0),
    }


def share_info(share: LinkShare) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "user": {"id": share.user_id, "full_name": share.user.full_name if share.user else None,
                 "email": share.user.email if share.user else None},
        "shared_by": share.sharer.full_name if share.sharer else None,
        "shared_at": share.created_at.isoformat(),
        "expires_at": share.expires_at.isoformat(),
        "expired": share.expires_at <= now,
    }


def rate_limit_per_code() -> int:
    return rate_limit.REDIRECT_CODE.limit  # read at call time, like the redirect (tests lower it)


# ---------- List ----------


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def link_filters(me: User, roles: dict[int, str], workspace_id: int | None, q: str, tag: str | None):
    """The links a list shows, before the tab (view) and order. Row-level security has already narrowed the
    rows to what you may see (FR-L4); on top of that, the Links pages show only workspaces you're in (company
    coordinators: all of them). Links shared with you from other workspaces are on "Shared with me"."""
    base = select(Link).join(Link.owner)
    if me.role.name != COORDINATOR:
        base = base.where(Link.workspace_id.in_(list(roles)))
    if workspace_id is not None:
        base = base.where(Link.workspace_id == workspace_id)
    if q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        base = base.where(or_(Link.code.ilike(pattern), Link.title.ilike(pattern), Link.destination.ilike(pattern)))
    if tag:
        base = base.where(Link.tags.contains([tag.strip().lower()]))  # tags @> {tag}: uses the GIN index
    return base


def tab_and_order(me: User, view: View, sort: Sort):
    live = Link.deleted_at.is_(None)
    chosen = {
        "all": live,
        "mine": live & (Link.owner_id == me.id),
        "owner_disabled": live & User.disabled_at.is_not(None),
        "trash": Link.deleted_at.is_not(None),
    }[view]
    order = {
        "newest": [Link.deleted_at.desc() if view == "trash" else Link.created_at.desc(), Link.id.desc()],
        "oldest": [Link.created_at.asc(), Link.id.asc()],
        "title": [func.lower(func.coalesce(Link.title, Link.code)).asc(), Link.id.asc()],
    }[sort]
    return chosen, order


@router.get("")
async def list_links(
    workspace_id: int | None = None,
    view: View = "all",
    q: str = Query("", max_length=200),
    tag: str | None = Query(None, max_length=30),
    sort: Sort = "newest",
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    me: User = Depends(can_see_links),
    db: AsyncSession = Depends(get_db),
):
    try:
        roles = await my_workspace_roles(db, me)
        base = link_filters(me, roles, workspace_id, q, tag)

        # How many in each tab, for the same workspace / search / tag.
        live = Link.deleted_at.is_(None)
        counts = (await db.execute(
            base.with_only_columns(
                func.count().filter(live),
                func.count().filter(live & (Link.owner_id == me.id)),
                func.count().filter(live & User.disabled_at.is_not(None)),
                func.count().filter(Link.deleted_at.is_not(None)),
            ).order_by(None)
        )).one()

        chosen, order = tab_and_order(me, view, sort)
        links = (await db.scalars(
            base.where(chosen).order_by(*order).limit(limit).offset(offset)
            .options(selectinload(Link.owner), selectinload(Link.workspace))
        )).all()
        names = await names_of(db, list(links))
        clicks = await clicks_since(db, [link.id for link in links])
        return {
            "links": [{**link_info(link, me, roles, names), "clicks_30d": clicks.get(link.id, 0)} for link in links],
            "counts": {"all": counts[0], "mine": counts[1], "owner_disabled": counts[2], "trash": counts[3]},
            "trash_days": config.TRASH_DAYS,
            "short_base": config.SHORT_LINK_BASE_URL,  # for the "localhost:8000/ ___" alias box
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "listing links", exc) from exc


# ---------- Create ----------


async def workspace_for_new_link(db: AsyncSession, workspace_id: int, me: User) -> tuple[Workspace, str]:
    workspace = await db.scalar(select(Workspace).where(Workspace.id == workspace_id))
    role = (await my_workspace_roles(db, me)).get(workspace_id)
    if workspace is None:
        raise AppError(404, "WORKSPACE_NOT_FOUND", "There's no such workspace, or you're not in it.")
    if role not in (COORDINATOR, MEMBER):
        raise AppError(403, "CANT_CREATE_HERE", "Only this workspace's coordinators and members can create links in it.")
    if workspace.archived_at is not None:
        raise AppError(409, "WORKSPACE_ARCHIVED", "This workspace is archived. Restore it to add links.")
    return workspace, role


def short_aliases_ok(me: User, role_here: str) -> bool:
    """Aliases of 3 characters or fewer: coordinators only (FR-L2), in a workspace they coordinate."""
    return can(me, Action.SHORT_ALIAS) and role_here == COORDINATOR


async def code_taken(db: AsyncSession, code: str) -> bool:
    # Codes are global; this asks across every company and answers only true/false (migration 0013).
    return bool(await db.scalar(text("SELECT snip_code_taken(:c)"), {"c": code}))


@router.get("/alias-check")
async def alias_check(alias: str = Query(..., max_length=100), workspace_id: int = Query(...),
                      me: User = Depends(can_create), db: AsyncSession = Depends(get_db)):
    try:
        _, role = await workspace_for_new_link(db, workspace_id, me)
        try:
            code = check_alias(alias, short_allowed=short_aliases_ok(me, role))
        except AppError as problem:
            return {"available": False, "error": problem.error, "message": problem.message}
        if await code_taken(db, code):
            return {"available": False, "error": "ALIAS_TAKEN", "message": f"'{code}' is already taken."}
        return {"available": True, "short_url": short_url(code)}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "checking the alias", exc) from exc


@router.post("", status_code=201)
async def create_link(body: LinkIn, request: Request, me: User = Depends(can_create), db: AsyncSession = Depends(get_db)):
    """FR-ID2: with an Idempotency-Key header, sending the same request again returns the first link (and
    header Idempotent-Replayed: true) instead of making a second one (services/idempotency.py)."""
    try:
        claimed = await idempotency.claim(db, request, me, "POST /links", body)
        if isinstance(claimed, JSONResponse):
            return claimed  # this key already made a link: the same answer, nothing new
        workspace, role = await workspace_for_new_link(db, body.workspace_id, me)
        destination = check_destination(body.destination)
        title, tags = clean_title(body.title), clean_tags(body.tags)
        if body.alias and body.alias.strip():
            code = check_alias(body.alias, short_allowed=short_aliases_ok(me, role))
            if await code_taken(db, code):
                raise AppError(409, "ALIAS_TAKEN", f"'{code}' is already taken. Try another.")
        else:
            for _ in range(5):  # a clash is about one in a trillion; five tries is plenty
                code = new_code()
                if not await code_taken(db, code):
                    break
            else:
                raise AppError(503, "CODE_UNAVAILABLE", "Couldn't find a free short code. Please try again.")

        link = Link(workspace_id=workspace.id, owner_id=me.id, code=code, destination=destination, title=title, tags=tags)
        db.add(link)
        try:
            await db.flush()
        except IntegrityError:  # someone took the same code a moment ago (the unique index decides)
            await db.rollback()
            raise AppError(409, "ALIAS_TAKEN", f"'{code}' was just taken. Try another.") from None
        await record(db, link, me, "created", {"code": code, "destination": destination})
        answer = await show(db, link.id, me)
        await idempotency.remember(db, claimed, 201, answer)  # same transaction: the link and its key commit together
        await db.commit()
        await forget(code)  # someone may have tried this code before it existed: drop the cached "no such code"
        log.info("User %s created link %s (%s code) in workspace %s", me.id, link.id, "custom" if body.alias else "random", workspace.id)
        return answer
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "creating the link", exc) from exc


# ---------- One link ----------


@router.get("/{link_id}")
async def get_one(link_id: int, me: User = Depends(can_see_links), db: AsyncSession = Depends(get_db)):
    try:
        return await show(db, link_id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "loading the link", exc) from exc


@router.patch("/{link_id}")
async def edit_link(link_id: int, body: LinkEditIn, me: User = Depends(can_create), db: AsyncSession = Depends(get_db)):
    """FR-L3: the destination can change any time; the very next redirect uses it. The code never changes."""
    try:
        link = await get_link(db, link_id)
        if link.deleted_at is not None:
            raise AppError(409, "LINK_IN_TRASH", "This link is in Trash. Restore it first.")
        ensure_changeable(link, me, await my_workspace_roles(db, me))
        changes: dict[str, list] = {}
        new = {
            "destination": check_destination(body.destination) if body.destination is not None else link.destination,
            "title": clean_title(body.title) if body.title is not None else link.title,
            "tags": clean_tags(body.tags) if body.tags is not None else link.tags,
        }
        for field, value in new.items():
            if value != getattr(link, field):
                changes[field] = [getattr(link, field), value]
                setattr(link, field, value)
        if changes:
            link.updated_at, link.updated_by = datetime.now(timezone.utc), me.id
            await record(db, link, me, "edited", changes)
            await db.commit()
            if "destination" in changes:
                await forget(link.code)  # the very next click goes to the new destination (FR-L3, AC8)
            log.info("User %s edited link %s: %s", me.id, link.id, ", ".join(changes))
        return await show(db, link.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "saving the link", exc) from exc


@router.post("/{link_id}/owner")
async def change_owner(link_id: int, body: OwnerIn, me: User = Depends(can_create), db: AsyncSession = Depends(get_db)):
    """The design's "Change owner" / "Reassign" (for links whose owner was disabled). Coordinators only."""
    try:
        link = await get_link(db, link_id)
        roles = await my_workspace_roles(db, me)
        if roles.get(link.workspace_id) != COORDINATOR:
            raise AppError(403, "NOT_WORKSPACE_COORDINATOR", "Only this workspace's coordinators can change a link's owner.")
        if link.deleted_at is not None:
            raise AppError(409, "LINK_IN_TRASH", "This link is in Trash. Restore it first.")
        ensure_changeable(link, me, roles)
        new_owner = await db.scalar(
            select(User).join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(User.id == body.user_id, WorkspaceMember.workspace_id == link.workspace_id,
                   WorkspaceMember.role.in_((COORDINATOR, MEMBER)))
        )
        if new_owner is None:
            raise AppError(400, "OWNER_NOT_IN_WORKSPACE", "The new owner must be a coordinator or member of this workspace.")
        if new_owner.disabled_at is not None or not new_owner.is_active:
            raise AppError(409, "USER_NOT_ACTIVE", f"{new_owner.full_name} isn't active, so they can't own links.")
        if new_owner.id != link.owner_id:
            old, old_id = link.owner.full_name, link.owner_id
            link.owner_id, link.updated_at, link.updated_by = new_owner.id, datetime.now(timezone.utc), me.id
            await record(db, link, me, "owner_changed", {"owner": [old, new_owner.full_name]},
                         previous_owner_id=old_id, owner_name=new_owner.full_name)
            await db.commit()
            log.info("User %s gave link %s to user %s", me.id, link.id, new_owner.id)
        return await show(db, link.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "changing the owner", exc) from exc


@router.delete("/{link_id}")
async def trash_link(link_id: int, me: User = Depends(can_create), db: AsyncSession = Depends(get_db)):
    """FR-L5: to Trash. It stops redirecting at once and is erased after TRASH_DAYS. No early erase."""
    try:
        link = await get_link(db, link_id)
        if link.deleted_at is not None:
            raise AppError(409, "LINK_IN_TRASH", "This link is already in Trash.")
        ensure_changeable(link, me, await my_workspace_roles(db, me))
        link.deleted_at, link.deleted_by = datetime.now(timezone.utc), me.id
        await record(db, link, me, "trashed")
        await delayed.erase_later(db, link)  # FR-DJ1: erased in 30 days unless restored first; commits with the move
        await db.commit()
        await forget(link.code)  # stops redirecting at once: 410 from the next click (FR-L5)
        log.info("User %s moved link %s to Trash", me.id, link.id)
        return await show(db, link.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "deleting the link", exc) from exc


@router.post("/{link_id}/restore")
async def restore_link(link_id: int, me: User = Depends(can_create), db: AsyncSession = Depends(get_db)):
    try:
        link = await get_link(db, link_id)
        if link.deleted_at is None:
            raise AppError(409, "LINK_NOT_IN_TRASH", "This link isn't in Trash.")
        ensure_changeable(link, me, await my_workspace_roles(db, me))
        if datetime.now(timezone.utc) >= erase_at(link):  # due for erasing; its erase message just hasn't arrived yet
            raise AppError(410, "LINK_ERASED", f"This link was deleted more than {config.TRASH_DAYS} days ago and can't come back.")
        link.deleted_at = link.deleted_by = None  # its erase message still arrives, sees this, and does nothing
        await record(db, link, me, "restored")
        await db.commit()
        await forget(link.code)  # redirects again from the next click
        log.info("User %s restored link %s", me.id, link.id)
        return await show(db, link.id, me)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "restoring the link", exc) from exc
