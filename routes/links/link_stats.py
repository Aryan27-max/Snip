"""Routes: click stats, CSV files and limit alerts (PRD v1.1 FR-L6, "See click stats / export CSV": coordinators,
members, viewers; the per-link limit alert for coordinators).

    GET /links/{id}/stats        → ?days=30 &tz=Asia/Kolkata   clicks, unique visitors, top source, clicks per
                                   day, sources, devices, countries (services/links/stats.py)
    GET /links/{id}/clicks.csv   → the same period, one row per click: time, source, device, country
    GET /links/export.csv        → the Links page as a file: same workspace / tab / search / tag / order (built in
                                   the request, up to 10,000 links; the Links page itself now asks for it as a
                                   report, built in the background: POST /reports kind "links", Phase 21)
    GET /links/alerts            → links of yours that went over their per-minute limit in the last day
                                   (coordinators of their workspace; others get an empty list)

Who sees what: whoever can see the link (row-level security decides, including a Viewer with an unexpired
share). A link you can't see answers 404, like one that doesn't exist.
"""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.db import get_db
from database.models import Link, LinkAlert, User
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import Action, require
from routes.links.links import Sort, View, get_link, link_filters, my_workspace_roles, tab_and_order
from services import rate_limit
from services.links.links import short_url
from services.links.stats import clicks_since, csv_file, link_clicks, link_stats

router = APIRouter(prefix="/links", tags=["links"])
log = get_logger("routes.links.link_stats")
can_see_stats = require(Action.SEE_STATS)  # coordinators, members, viewers

EXPORT_MAX = 10_000  # links in one file
Days = Query(30, ge=1, le=365)
TimeZone = Query("UTC", max_length=64)


@router.get("/alerts")
async def recent_alerts(me: User = Depends(can_see_stats), db: AsyncSession = Depends(get_db)):
    """Row-level security returns alerts only to the coordinators of the link's workspace."""
    try:
        rows = (await db.scalars(
            select(LinkAlert).join(LinkAlert.link)
            .where(LinkAlert.created_at >= datetime.now(timezone.utc) - timedelta(days=1), Link.deleted_at.is_(None))
            .order_by(LinkAlert.window_start.desc()).limit(50).options(selectinload(LinkAlert.link))
        )).all()
        return {"alerts": [
            {"link_id": a.link_id, "code": a.link.code, "short_url": short_url(a.link.code), "title": a.link.title,
             "at": a.window_start.isoformat(), "limit": rate_limit.REDIRECT_CODE.limit}
            for a in rows
        ]}
    except Exception as exc:
        raise await unexpected(db, "loading alerts", exc) from exc


LINKS_HEADER = ["Short link", "Title", "Destination", "Workspace", "Owner", "Tags", "Created", "Status", "Clicks (30 days)"]


async def links_rows(db: AsyncSession, me: User, workspace_id: int | None, view: View, q: str, tag: str | None,
                     sort: Sort, limit: int) -> list[tuple]:
    """The Links page's rows as a file has them, up to limit + 1 (one more than allowed means "too many").
    Also the report worker's "links" export (services/admin/reports.py), run as the person who asked."""
    roles = await my_workspace_roles(db, me)
    chosen, order = tab_and_order(me, view, sort)
    links = (await db.scalars(
        link_filters(me, roles, workspace_id, q, tag).where(chosen).order_by(*order).limit(limit + 1)
        .options(selectinload(Link.owner), selectinload(Link.workspace))
    )).all()
    clicks = await clicks_since(db, [link.id for link in links])
    return [
        (short_url(link.code), link.title, link.destination, link.workspace.name if link.workspace else "",
         link.owner.full_name, " ".join(link.tags), link.created_at.date().isoformat(),
         "in Trash" if link.deleted_at else "live", clicks.get(link.id, 0))
        for link in links
    ]


@router.get("/export.csv")
async def export_links(
    workspace_id: int | None = None,
    view: View = "all",
    q: str = Query("", max_length=200),
    tag: str | None = Query(None, max_length=30),
    sort: Sort = "newest",
    me: User = Depends(can_see_stats),
    db: AsyncSession = Depends(get_db),
):
    try:
        rows = await links_rows(db, me, workspace_id, view, q, tag, sort, EXPORT_MAX)
        if len(rows) > EXPORT_MAX:
            raise AppError(422, "TOO_MANY_LINKS", f"More than {EXPORT_MAX:,} links. Pick one workspace or search first.")
        header = LINKS_HEADER
        log.info("User %s exported %d links", me.id, len(rows))
        return csv_file(f"snip-links-{view}.csv", header, rows)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "exporting links", exc) from exc


@router.get("/{link_id}/stats")
async def stats(link_id: int, days: int = Days, tz: str = TimeZone,
                me: User = Depends(can_see_stats), db: AsyncSession = Depends(get_db)):
    try:
        link = await get_link(db, link_id)  # 404 if you can't see it
        return await link_stats(db, link.id, days, tz)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "loading stats", exc) from exc


@router.get("/{link_id}/clicks.csv")
async def clicks_csv(link_id: int, days: int = Days, tz: str = TimeZone,
                     me: User = Depends(can_see_stats), db: AsyncSession = Depends(get_db)):
    try:
        link = await get_link(db, link_id)
        rows = await link_clicks(db, link.id, days, tz)
        log.info("User %s exported %d clicks of link %s", me.id, len(rows), link.id)
        return csv_file(f"snip-{link.code}-clicks-{days}d.csv", ["Time", "Source", "Device", "Country"], rows)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "exporting clicks", exc) from exc
