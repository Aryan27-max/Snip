"""Routes: sharing one link with a Viewer (PRD v1.1 section 8, Option B: FR-S1–S5, AC7; migration 0015).

    GET    /links/shared                      → links shared with you: who shared them and when access ends
    GET    /links/shared.csv                  → the same, as a file
    GET    /links/{id}/share-candidates       → ?q=  people to pick from, and why some can't be picked (FR-S2)
    POST   /links/{id}/shares                 → {user_id, days? | expires_at?}  share, or change the end date
    DELETE /links/{id}/shares/{user_id}       → take the share away at once

Who may share: the workspace's coordinators any link; its members only their own (the matrix's "own links
only"); live links in live workspaces. With whom: only an ACTIVE Viewer of the company (FR-S1): invited by
an admin, signed up, not disabled. Anyone else gets 422 with the reason; Members and Coordinators should be
added to the workspace instead. Every share ends (FR-S3): after 30 days unless another end is chosen, at
most a year. An ended share stops working by itself; nothing has to delete it. Sharing again changes the
end date. Postgres row-level security checks all of this again (migration 0015).

What a Viewer gets: that link and its stats, read-only. Not the rest of its workspace, not its history.
"""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.db import get_db
from database.models import Link, LinkShare, Role, User, WorkspaceMember
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import COORDINATOR, MEMBER, VIEWER, Action, require
from routes.links.links import (
    can_see_links,
    escape_like,
    get_link,
    label,
    may_share,
    my_workspace_roles,
    record,
    share_info,
    shared_workspace_names,
)
from services.messaging import delayed
from services.links.links import short_url
from services.links.stats import clicks_since, csv_file

router = APIRouter(prefix="/links", tags=["sharing"])
log = get_logger("routes.links.link_sharing")
can_share = require(Action.SHARE_OWN_LINK)  # coordinators and members (which links: checked per link)

DEFAULT_DAYS = 30  # FR-S3 and the PRD's "Share default end: 30 days"
MAX_DAYS = 365


class ShareIn(BaseModel):
    user_id: int
    days: int | None = Field(default=None, ge=1, le=MAX_DAYS)  # from today; default 30
    expires_at: datetime | None = None  # or an exact end (the PRD's API names this one)


# ---------- Shared with me (FR-S5) ----------


async def my_shares(db: AsyncSession, me: User) -> list[dict]:
    """Unexpired shares of live links. Row-level security hides a link in Trash, so its share drops out too."""
    shares = (await db.scalars(
        select(LinkShare).join(LinkShare.link)
        .where(LinkShare.user_id == me.id, LinkShare.expires_at > func.now())
        .order_by(LinkShare.created_at.desc())
        .options(selectinload(LinkShare.link).selectinload(Link.owner), selectinload(LinkShare.link).selectinload(Link.workspace),
                 selectinload(LinkShare.sharer))
    )).all()
    links = [share.link for share in shares]
    names = await shared_workspace_names(db, links)
    clicks = await clicks_since(db, [link.id for link in links])
    rows = []
    for share in shares:
        link = share.link
        workspace = link.workspace.name if link.workspace else names.get(link.workspace_id)
        rows.append({
            "link": {"id": link.id, "code": link.code, "short_url": short_url(link.code), "title": link.title,
                     "destination": link.destination, "workspace": workspace,
                     "owner": link.owner.full_name if link.owner else None},
            "shared_by": share.sharer.full_name if share.sharer else None,
            "shared_at": share.created_at.isoformat(),
            "expires_at": share.expires_at.isoformat(),
            "clicks_30d": clicks.get(link.id, 0),
        })
    return rows


@router.get("/shared")
async def shared_with_me(me: User = Depends(can_see_links), db: AsyncSession = Depends(get_db)):
    try:
        return {"shares": await my_shares(db, me)}
    except Exception as exc:
        raise await unexpected(db, "loading links shared with you", exc) from exc


SHARED_HEADER = ["Short link", "Title", "Destination", "Workspace", "Shared by", "Shared on", "Access ends", "Clicks (30 days)"]


async def shared_rows(db: AsyncSession, me: User) -> list[tuple]:
    """"Shared with me" as a file has it. Also the report worker's "shared" export (services/admin/reports.py)."""
    return [
        (s["link"]["short_url"], s["link"]["title"], s["link"]["destination"], s["link"]["workspace"], s["shared_by"],
         s["shared_at"][:10], s["expires_at"][:10], s["clicks_30d"])
        for s in await my_shares(db, me)
    ]


@router.get("/shared.csv")
async def shared_with_me_csv(me: User = Depends(can_see_links), db: AsyncSession = Depends(get_db)):
    try:
        return csv_file("snip-shared-with-me.csv", SHARED_HEADER, await shared_rows(db, me))
    except Exception as exc:
        raise await unexpected(db, "exporting links shared with you", exc) from exc


# ---------- Sharing a link ----------


async def link_to_share(db: AsyncSession, link_id: int, me: User) -> Link:
    link = await get_link(db, link_id)
    role_here = (await my_workspace_roles(db, me)).get(link.workspace_id)
    if link.deleted_at is not None:
        raise AppError(409, "LINK_IN_TRASH", "This link is in Trash. Restore it before sharing it.")
    if link.workspace is not None and link.workspace.archived_at is not None:
        raise AppError(409, "WORKSPACE_ARCHIVED", "This link's workspace is archived, so its links can't be shared.")
    if not may_share(link, me, role_here):
        if role_here == MEMBER:
            raise AppError(403, "NOT_LINK_OWNER", "You can only share links you created. Ask a coordinator of this workspace.")
        raise AppError(403, "CANT_SHARE_LINK", "Only this workspace's coordinators and the link's owner can share it.")
    return link


def why_not(user: User, in_workspace: bool) -> str | None:
    """None if this person can be given the link; otherwise the reason the picker shows (FR-S2)."""
    role = user.role.name
    if role == MEMBER:
        return "Member · add them to the workspace instead"
    if role == COORDINATOR:
        return "Coordinator · already sees every workspace's links"
    if role != VIEWER:
        return "Admins don't use workspaces"
    if user.disabled_at is not None:
        return "Viewer · disabled"
    if not user.is_active:
        return "Viewer · invite not accepted yet"
    if in_workspace:
        return "Viewer · already in this workspace, sees all its links"
    return None


@router.get("/{link_id}/share-candidates")
async def share_candidates(link_id: int, q: str = Query("", max_length=100),
                           me: User = Depends(can_share), db: AsyncSession = Depends(get_db)):
    try:
        link = await link_to_share(db, link_id, me)
        people = select(User).join(User.role).where(User.id != me.id, Role.name != "admin")
        if q.strip():
            pattern = f"%{escape_like(q.strip())}%"
            people = people.where(or_(User.full_name.ilike(pattern), User.email.ilike(pattern)))
        users = (await db.scalars(people.order_by(func.lower(User.full_name)).limit(50).options(selectinload(User.role)))).all()
        members = set(await db.scalars(select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == link.workspace_id)))
        shared = {s.user_id: s for s in await db.scalars(select(LinkShare).where(LinkShare.link_id == link.id))}
        now = datetime.now(timezone.utc)
        candidates = []
        for user in users:
            reason = why_not(user, user.id in members)
            share = shared.get(user.id)
            candidates.append({
                "id": user.id, "full_name": user.full_name, "email": user.email, "role": user.role.name,
                "selectable": reason is None, "reason": reason,
                "shared_until": share.expires_at.isoformat() if share and share.expires_at > now else None,
            })
        candidates.sort(key=lambda c: (not c["selectable"], c["full_name"].lower()))  # pickable ones first
        return {"candidates": candidates[:20], "default_days": DEFAULT_DAYS, "max_days": MAX_DAYS}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "loading people to share with", exc) from exc


def end_date(body: ShareIn) -> datetime:
    now = datetime.now(timezone.utc)
    if body.expires_at is None:
        return now + timedelta(days=body.days or DEFAULT_DAYS)
    end = body.expires_at if body.expires_at.tzinfo else body.expires_at.replace(tzinfo=timezone.utc)
    if end <= now + timedelta(minutes=1):
        raise AppError(422, "SHARE_END_INVALID", "The end date must be in the future.")
    if end > now + timedelta(days=MAX_DAYS + 1):
        raise AppError(422, "SHARE_END_INVALID", f"A share can last at most {MAX_DAYS} days.")
    return end


@router.post("/{link_id}/shares")
async def share(link_id: int, body: ShareIn, me: User = Depends(can_share), db: AsyncSession = Depends(get_db)):
    try:
        link = await link_to_share(db, link_id, me)
        until = end_date(body)
        person = await db.scalar(select(User).where(User.id == body.user_id).options(selectinload(User.role)))
        if person is None:  # not in your company (row-level security), or no such person
            raise AppError(422, "NOT_ACTIVE_VIEWER", "Links can only be shared with an active Viewer of your company.")
        in_workspace = await db.scalar(select(func.count()).select_from(WorkspaceMember).where(
            WorkspaceMember.workspace_id == link.workspace_id, WorkspaceMember.user_id == person.id)) > 0
        reason = why_not(person, in_workspace)
        if reason is not None:
            code = "ALREADY_IN_WORKSPACE" if in_workspace and person.role.name == VIEWER and person.is_active else "NOT_ACTIVE_VIEWER"
            raise AppError(409 if code == "ALREADY_IN_WORKSPACE" else 422, code,
                           f"{person.full_name} can't be given this link: {reason.split(' · ', 1)[-1]}.")

        existing = await db.scalar(select(LinkShare).where(LinkShare.link_id == link.id, LinkShare.user_id == person.id))
        if existing is None:
            existing = LinkShare(link_id=link.id, user_id=person.id, shared_by=me.id, expires_at=until)
            db.add(existing)
        else:  # sharing again: a new end date (and it counts as shared by you, today)
            existing.expires_at, existing.shared_by, existing.created_at = until, me.id, datetime.now(timezone.utc)
        again = existing.id is not None  # already shared with them: a new end date
        await db.flush()  # gives a new share its id, for the event and the reminder
        await record(db, link, me, "shared", {"with": person.full_name, "until": until.isoformat()},
                     share_id=existing.id, viewer_id=person.id, viewer_name=person.full_name,
                     expires_at=until.isoformat(), again=again)
        # FR-DJ2: share.expiring a day before the end. An earlier reminder for an older end date finds the date
        # changed when it arrives, and does nothing. Saved in the outbox with the share: both, or neither.
        await delayed.remind_share_ending(db, link.company_id, existing.id, link.id, person.id, me.id, until,
                                          link_label=label(link), viewer_name=person.full_name)
        await db.commit()
        log.info("User %s shared link %s with user %s until %s", me.id, link.id, person.id, until.date())
        return await shares_of(db, link.id)
    except AppError:
        raise
    except IntegrityError as exc:  # two people shared it at the same moment
        await db.rollback()
        raise AppError(409, "SHARE_CHANGED", "Someone changed this share at the same time. Please try again.") from exc
    except Exception as exc:
        raise await unexpected(db, "sharing the link", exc) from exc


@router.delete("/{link_id}/shares/{user_id}")
async def unshare(link_id: int, user_id: int, me: User = Depends(can_share), db: AsyncSession = Depends(get_db)):
    """Allowed in Trash and in archived workspaces too: taking access away is always possible."""
    try:
        link = await get_link(db, link_id)
        roles = await my_workspace_roles(db, me)
        if not (roles.get(link.workspace_id) == COORDINATOR or (link.owner_id == me.id and roles.get(link.workspace_id) == MEMBER)):
            raise AppError(403, "CANT_SHARE_LINK", "Only this workspace's coordinators and the link's owner can change who it's shared with.")
        existing = await db.scalar(select(LinkShare).where(LinkShare.link_id == link.id, LinkShare.user_id == user_id)
                                   .options(selectinload(LinkShare.user)))
        if existing is None:
            raise AppError(404, "SHARE_NOT_FOUND", "This link isn't shared with that person.")
        await db.delete(existing)
        await record(db, link, me, "unshared", {"with": existing.user.full_name if existing.user else None},
                     viewer_id=user_id)
        await db.commit()
        log.info("User %s removed user %s's share of link %s", me.id, user_id, link.id)
        return await shares_of(db, link.id)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "removing the share", exc) from exc


async def shares_of(db: AsyncSession, link_id: int) -> dict:
    shares = (await db.scalars(
        select(LinkShare).where(LinkShare.link_id == link_id).order_by(LinkShare.expires_at.desc())
        .options(selectinload(LinkShare.user), selectinload(LinkShare.sharer)).execution_options(populate_existing=True)
    )).all()
    return {"shares": [share_info(share) for share in shares]}
