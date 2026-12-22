"""Reports: asked for here, built in the background (Phase 21; PRD FR-RP1–RP7, AC17). How they're built:
services/admin/reports.py.

    POST   /reports                     ask for one → 202 at once, with its id (it's queued; the page shows its
                                        progress). With an Idempotency-Key header, sending it again gives the same
                                        report, not a second one (FR-ID2)
    GET    /reports                     my reports (the last 50) and my weekly ones
    GET    /reports/{id}/download       the file, while it's ready: 404 not mine · 409 not ready · 410 expired
    POST   /reports/{id}/cancel         stop a waiting or running one → 204 · 409 if it isn't waiting any more
    DELETE /reports/schedules/{id}      stop a weekly one → 204

Who: coordinators, members and viewers (Action.MAKE_REPORTS); an admin gets 403. Each person sees only their
own reports, and a report holds only what its person can see (row-level security, FR-RP5).

THE BODY of POST /reports
    kind          "clicks" (default) · "links" (the Links list) · "shared" (Shared with me)
    format        "pdf" (charts + tables) or "csv" (every click). The two lists are CSV only
    workspace_id  one workspace, or none for all of mine
    starts_on, ends_on, time_zone   the click report's days (both included), counted where the person is
    email_me      email me when it's ready (default true; the notice is in-app either way)
    repeat_weekly also make it every Monday at 08:00 for the week before (click reports only)
    filters       the Links list's view, q, tag and sort (kind "links" only)

    400 BAD_TIME_ZONE · 404 WORKSPACE_NOT_FOUND · 422 REPORT_RANGE_INVALID / REPORT_FORMAT_INVALID
    429 TOO_MANY_REPORTS (5 of mine are already waiting or being built)
"""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

import config
from database.db import get_db
from database.models import Report, ReportSchedule, User, Workspace
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import Action, require
from routes.links.links import Sort, View
from services import idempotency
from services.admin import reports
from services.messaging import outbox
from services.links.stats import zone

log = get_logger("routes.admin.reports")
router = APIRouter(prefix="/reports", tags=["reports"])
can_make_reports = require(Action.MAKE_REPORTS)
LIST_SIZE = 50


class ListFilters(BaseModel):
    """The Links list as it's shown: the same names as GET /links."""

    view: View = "all"
    q: str = Field("", max_length=200)
    tag: str | None = Field(None, max_length=30)
    sort: Sort = "newest"


class ReportIn(BaseModel):
    kind: Literal["clicks", "links", "shared"] = "clicks"
    format: Literal["pdf", "csv"] = "pdf"
    workspace_id: int | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    time_zone: str = Field("UTC", max_length=64)
    email_me: bool = True
    repeat_weekly: bool = False
    filters: ListFilters = Field(default_factory=ListFilters)


async def _workspace_name(db: AsyncSession, workspace_id: int | None) -> str | None:
    """Its name, if this person can see it (row-level security: coordinators see every one, others their own)."""
    if workspace_id is None:
        return None
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise AppError(404, "WORKSPACE_NOT_FOUND", "There's no such workspace, or you're not in it.")
    return workspace.name


def _check(body: ReportIn) -> None:
    """What makes a report impossible before it's even queued."""
    tz = zone(body.time_zone)  # 400 BAD_TIME_ZONE
    if body.kind != "clicks":
        if body.format != "csv":
            raise AppError(422, "REPORT_FORMAT_INVALID", "The Links and Shared lists are made as CSV files only.")
        if body.repeat_weekly:
            raise AppError(422, "REPORT_FORMAT_INVALID", "Only click reports can repeat every Monday.")
        if body.kind == "shared" and body.workspace_id is not None:
            raise AppError(422, "REPORT_FORMAT_INVALID", "Links shared with you aren't picked by workspace.")
        return
    if body.starts_on is None or body.ends_on is None:
        raise AppError(422, "REPORT_RANGE_INVALID", "Pick the first and the last day.")
    if body.starts_on > body.ends_on:
        raise AppError(422, "REPORT_RANGE_INVALID", "The first day is after the last day.")
    today = reports.now().astimezone(tz).date()
    if body.ends_on > today:
        raise AppError(422, "REPORT_RANGE_INVALID", "The last day can't be after today.")
    if (body.ends_on - body.starts_on).days + 1 > config.REPORT_MAX_DAYS:
        raise AppError(422, "REPORT_RANGE_INVALID", f"One report covers at most {config.REPORT_MAX_DAYS} days.")


async def _waiting(db: AsyncSession, me: User) -> int:
    return await db.scalar(select(func.count()).select_from(Report).where(
        Report.requested_by == me.id, Report.status.in_(reports.WAITING)))


@router.post("", status_code=202)
async def ask_for_report(body: ReportIn, request: Request, me: User = Depends(can_make_reports),
                         db: AsyncSession = Depends(get_db)):
    """FR-RP1: saves the report (queued) and its report.requested message together, and answers at once (202)."""
    try:
        claimed = await idempotency.claim(db, request, me, "POST /reports", body)
        if isinstance(claimed, JSONResponse):
            return claimed  # this key already asked for a report: the same answer, nothing new
        _check(body)
        name = await _workspace_name(db, body.workspace_id)
        if await _waiting(db, me) >= config.REPORTS_WAITING_MAX:
            raise AppError(429, "TOO_MANY_REPORTS", f"You already have {config.REPORTS_WAITING_MAX} reports waiting. "
                           "Wait for one to finish, or cancel one.")
        report = await reports.new_report(
            db, me, kind=body.kind, fmt=body.format, workspace_id=body.workspace_id, workspace_name=name,
            starts_on=body.starts_on if body.kind == "clicks" else None,
            ends_on=body.ends_on if body.kind == "clicks" else None, time_zone=zone(body.time_zone).key,
            email_me=body.email_me, filters=body.filters.model_dump() if body.kind == "links" else {},
            weekly=body.repeat_weekly)
        schedule = None
        if body.repeat_weekly:
            schedule = await reports.repeat(db, me, body.workspace_id, body.format, body.email_me, zone(body.time_zone).key)
        answer = {**reports.report_info(report, name, await reports.position(db, report.id)),
                  "schedule": reports.schedule_info(schedule, name) if schedule else None}
        await idempotency.remember(db, claimed, 202, answer)  # same transaction: the report and its key commit together
        await db.commit()
        log.info("User %s asked for report %s (%s, %s)", me.id, report.id, body.kind, body.format)
        return answer
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "asking for the report", exc) from exc


@router.get("")
async def my_reports(me: User = Depends(can_make_reports), db: AsyncSession = Depends(get_db)):
    try:
        mine = (await db.scalars(select(Report).where(Report.requested_by == me.id).order_by(Report.id.desc())
                                 .limit(LIST_SIZE).options(selectinload(Report.workspace)))).all()
        schedules = (await db.scalars(select(ReportSchedule).where(ReportSchedule.user_id == me.id)
                                      .order_by(ReportSchedule.id).options(selectinload(ReportSchedule.workspace)))).all()
        items = []
        for report in mine:
            place = await reports.position(db, report.id) if report.status == "queued" else None
            items.append(reports.report_info(report, report.workspace.name if report.workspace else None, place))
        return {
            "reports": items,
            "schedules": [reports.schedule_info(s, s.workspace.name if s.workspace else None) for s in schedules],
            "waiting": sum(1 for r in mine if r.status in reports.WAITING),
            "max_waiting": config.REPORTS_WAITING_MAX,
            "link_days": config.REPORT_LINK_DAYS,
            "keep_days": config.REPORTS_KEEP_DAYS,
            "max_days": config.REPORT_MAX_DAYS,
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "listing your reports", exc) from exc


async def _mine(db: AsyncSession, me: User, report_id: int) -> Report:
    report = await db.scalar(select(Report).where(Report.id == report_id, Report.requested_by == me.id))
    if report is None:
        raise AppError(404, "REPORT_NOT_FOUND", "There's no such report.")
    return report


@router.get("/{report_id}/download")
async def download(report_id: int, me: User = Depends(can_make_reports), db: AsyncSession = Depends(get_db)):
    """The file itself (AC17): only its person, only while ready (REPORT_LINK_DAYS after it was built)."""
    try:
        report = await _mine(db, me, report_id)
        status = reports.status_now(report)
        if status == "expired":
            raise AppError(410, "REPORT_EXPIRED", f"Reports can be downloaded for {config.REPORT_LINK_DAYS} days. "
                           "Ask for it again.")
        if status != "ready":
            raise AppError(409, "REPORT_NOT_READY", {"queued": "It's waiting to be built.", "running": "It's being built.",
                                                      "failed": "It couldn't be made. Try again.",
                                                      "cancelled": "It was cancelled."}.get(status, "It isn't ready."))
        path = reports.file_path(report)
        if not path.is_file():
            log.warning("Report %s is ready but its file is missing", report.id)
            raise AppError(410, "REPORT_EXPIRED", "Its file is gone. Ask for it again.")
        log.info("User %s downloaded report %s", me.id, report.id)
        return FileResponse(path, media_type=reports.MEDIA[report.format], filename=report.file_name,
                            headers={"Cache-Control": "no-store"})
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "downloading the report", exc) from exc


@router.post("/{report_id}/cancel", status_code=204)
async def cancel(report_id: int, me: User = Depends(can_make_reports), db: AsyncSession = Depends(get_db)):
    """A waiting report is skipped when its message comes; a running one stops at its next step."""
    try:
        stopped = (await db.execute(update(Report).where(
            Report.id == report_id, Report.requested_by == me.id, Report.status.in_(reports.WAITING)
        ).values(status="cancelled", step=None, next_try_at=None, finished_at=reports.now()).returning(Report.id))).first()
        if stopped is None:
            report = await _mine(db, me, report_id)  # 404 if it isn't theirs
            raise AppError(409, "REPORT_NOT_WAITING", f"It's {reports.status_now(report)}: there's nothing to cancel.")
        await outbox.emit(db, "report.cancelled", me.company_id, {
            "actor_id": me.id, "actor_name": me.full_name, "target": f"report:{report_id}", "report_id": report_id})
        await db.commit()
        log.info("User %s cancelled report %s", me.id, report_id)
        return Response(status_code=204)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "cancelling the report", exc) from exc


@router.delete("/schedules/{schedule_id}", status_code=204)
async def stop_schedule(schedule_id: int, me: User = Depends(can_make_reports), db: AsyncSession = Depends(get_db)):
    """Its reports so far stay; no more are made."""
    try:
        gone = (await db.execute(delete(ReportSchedule).where(
            ReportSchedule.id == schedule_id, ReportSchedule.user_id == me.id).returning(ReportSchedule.id))).first()
        if gone is None:
            raise AppError(404, "SCHEDULE_NOT_FOUND", "There's no such weekly report.")
        await db.commit()
        log.info("User %s stopped weekly report %s", me.id, schedule_id)
        return Response(status_code=204)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "stopping the weekly report", exc) from exc
