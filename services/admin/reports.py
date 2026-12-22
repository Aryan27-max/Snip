"""Reports, built in the background (Phase 21; PRD FR-RP1–RP7, AC17, AC18).

A report is asked for now and built later; the person can leave the page.

    POST /reports    a reports row (queued) and a report.requested event in the outbox, ONE transaction → 202 at once
    the relay        report.requested → snip.events → reports.build (bound to it; the audit log hears it too)
    this worker      one report at a time (prefetch 1):
                       running, with a percentage the page shows ("62% · building charts")
                       reads the data AS THE PERSON WHO ASKED: row-level security gives the report exactly what
                         they can see on the screens, a Viewer's unexpired shares included (FR-RP5)
                       draws the PDF (charts + tables, services/admin/report_pdf.py) or writes the CSV, saves the file
                       ready, downloadable for REPORT_LINK_DAYS (7), and report.ready in the outbox, committed
                         together with "done" in processed_events
    report.ready     → the notification worker: an in-app notice, and an email if "Email me" was ticked (FR-RP3)
    a failure        tried again after 30 s, 2 min and 10 min (4 tries in all), then failed: the message waits in
                     reports.build.dlq and report.failed tells the person. "Try again" asks anew (FR-RP4, AC18)

KINDS
    clicks    the click report for one workspace (or all of yours) over some days: PDF, or CSV with every click
    links     the Links list as CSV: its tab, search, tag and order (FR-RP7)
    shared    "Shared with me" as CSV (FR-RP7)

ON A SCHEDULE (FR-RP6). "Repeat every Monday 08:00" saves a report_schedules row. The scheduler job makes each
week's report row and the same report.requested message, so the build can't tell the difference.

FILES are on disk: REPORTS_DIR/<company id>/<report id>.pdf|csv, written as .part and renamed when complete (a
download never sees half a file). Only the person who asked can download it, while it's ready (410 after 7 days).
The clean-up job deletes the file when it expires, and the row after REPORTS_KEEP_DAYS.

ONCE ONLY. The build runs inside handle_once (processed_events, consumer "reports"): the same message twice makes
one file and one report.ready. The report's status is a second guard: a cancelled or finished report isn't built.
"""

import asyncio
import csv
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import delete, distinct, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

import config
from database.db import SessionLocal
from database.models import Click, Link, Report, ReportSchedule, User, Workspace
from database.tenant import SYSTEM, use_context, use_person
from middleware.logs import get_logger
from middleware.permissions import MATRIX, Action
# The two list exports are the screens' own, so a report holds exactly what the page shows (FR-RP7).
from routes.links.link_sharing import SHARED_HEADER, shared_rows
from routes.links.link_stats import LINKS_HEADER, links_rows
from services.admin import report_pdf
from services.messaging import outbox, rabbit
from services.messaging.events import Event
from services.links.links import short_url
from services.links.stats import TOP, cell

log = get_logger("services.admin.reports")

CONSUMER = "reports"  # its name in processed_events
QUEUE = next(q for q in rabbit.QUEUES if q.name == "reports.build")
TRIES = 1 + len(QUEUE.retry_seconds)  # 4: the first, then after 30 s, 2 min and 10 min (FR-RP4)
REQUESTED, READY, FAILED = "report.requested", "report.ready", "report.failed"
WAITING = ("queued", "running")
MAKERS = MATRIX[Action.MAKE_REPORTS]  # coordinators, members, viewers
TOP_LINKS = 25  # rows in the PDF's "Top links"
MEDIA = {"pdf": "application/pdf", "csv": "text/csv; charset=utf-8"}
VIEWS = {"all": "", "mine": "Mine", "owner_disabled": "Owner disabled", "trash": "Trash"}
CLICKS_HEADER = ["Time", "Short link", "Title", "Workspace", "Source", "Device", "Country"]
STUCK_AFTER = timedelta(days=1)  # a report still waiting a day later is failed by the clean-up job


def now() -> datetime:
    """The time, in one place, so a test can move the clock (AC17: the download answers 410 after 7 days)."""
    return datetime.now(timezone.utc)


class Cancelled(Exception):
    """The person cancelled the report while it was being built: stop, and don't try again."""


class ReportProblem(rabbit.Permanent):
    """A reason the report can't be made that trying again won't fix, worded for the person: it's shown on the
    Reports page. It goes straight to reports.build.dlq, with no retries."""


# ---------- names ----------


def days_text(starts_on: date, ends_on: date) -> str:
    """5 Dec 2026 · 1–18 Dec 2026 · 25 Nov – 3 Dec 2026 · 25 Dec 2025 – 3 Jan 2026"""
    if starts_on == ends_on:
        return f"{starts_on.day} {starts_on:%b %Y}"
    if (starts_on.year, starts_on.month) == (ends_on.year, ends_on.month):
        return f"{starts_on.day}–{ends_on.day} {ends_on:%b %Y}"
    if starts_on.year == ends_on.year:
        return f"{starts_on.day} {starts_on:%b} – {ends_on.day} {ends_on:%b %Y}"
    return f"{starts_on.day} {starts_on:%b %Y} – {ends_on.day} {ends_on:%b %Y}"


def scope_text(workspace_id: int | None, workspace_name: str | None) -> str:
    if workspace_id is None:
        return "All your workspaces"
    return workspace_name or "A workspace you're no longer in"


def title(report: Report, workspace_name: str | None) -> str:
    """How the Reports page, the notice and the email name it, e.g. "Diwali Campaign 2026 · 1–18 Dec 2026"."""
    scope = scope_text(report.workspace_id, workspace_name)
    if report.kind == "clicks":
        return f"{scope} · {days_text(report.starts_on, report.ends_on)}"
    if report.kind == "links":
        view = VIEWS.get((report.filters or {}).get("view", "all"), "")
        return " · ".join(part for part in ("Links", scope, view) if part)
    return "Links shared with you"


def _slug(text_: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text_.lower()).strip("-")[:40] or "workspace"


def file_name(report: Report, workspace_name: str | None) -> str:
    """What the download is called, e.g. snip-clicks-diwali-campaign-2026-2026-12-01-to-2026-12-18.pdf"""
    scope = _slug(scope_text(report.workspace_id, workspace_name))
    if report.kind == "clicks":
        return f"snip-clicks-{scope}-{report.starts_on}-to-{report.ends_on}.{report.format}"
    if report.kind == "links":
        return f"snip-links-{scope}.csv"
    return "snip-shared-with-me.csv"


def file_path(report: Report) -> Path:
    """Where its file is. Made only of numbers and pdf/csv (the table checks both): no name a person typed."""
    return config.REPORTS_DIR / str(report.company_id) / f"{report.id}.{report.format}"


def human_size(size: int | None) -> str:
    if not size:
        return "0 KB"
    return f"{size / 1_000_000:.1f} MB" if size >= 1_000_000 else f"{max(1, round(size / 1000))} KB"


def status_now(report: Report) -> str:
    """Its status as the person sees it: a ready report whose 7 days are over is expired, even before the clean-up
    job has deleted its file."""
    if report.status == "ready" and report.expires_at is not None and report.expires_at <= now():
        return "expired"
    return report.status


async def position(db: AsyncSession, report_id: int) -> int:
    """1 = the next one the worker takes. Counts every company's waiting reports, but returns only a number."""
    return await db.scalar(select(func.snip_reports_ahead(report_id))) + 1


def report_info(report: Report, workspace_name: str | None, place: int | None = None) -> dict:
    status = status_now(report)
    return {
        "id": report.id,
        "kind": report.kind,
        "title": title(report, workspace_name),
        "format": report.format,
        "workspace": {"id": report.workspace_id, "name": workspace_name} if report.workspace_id else None,
        "starts_on": report.starts_on.isoformat() if report.starts_on else None,
        "ends_on": report.ends_on.isoformat() if report.ends_on else None,
        "time_zone": report.time_zone,
        "filters": report.filters or {},  # the Links list's view, search, tag and order ("Try again" sends them back)
        "status": status,
        "progress": report.progress,
        "step": report.step,
        "position": place if status == "queued" else None,  # "3rd in line"
        "attempts": report.attempts,
        "max_attempts": TRIES,
        "error": report.error,
        "email_me": report.email_me,
        "scheduled": report.scheduled,
        "created_at": report.created_at.isoformat(),
        "started_at": report.started_at.isoformat() if report.started_at else None,
        "finished_at": report.finished_at.isoformat() if report.finished_at else None,
        "next_try_at": report.next_try_at.isoformat() if report.next_try_at else None,
        "expires_at": report.expires_at.isoformat() if report.expires_at else None,
        "file_name": report.file_name if status == "ready" else None,
        "file_bytes": report.file_bytes,
        "can_download": status == "ready",
        "can_cancel": status in WAITING,
    }


def schedule_info(schedule: ReportSchedule, workspace_name: str | None) -> dict:
    return {
        "id": schedule.id,
        "title": f"Every Monday 08:00 · {scope_text(schedule.workspace_id, workspace_name)} · {schedule.format.upper()}",
        "workspace": {"id": schedule.workspace_id, "name": workspace_name} if schedule.workspace_id else None,
        "format": schedule.format,
        "email_me": schedule.email_me,
        "time_zone": schedule.time_zone,
        "next_run_at": schedule.next_run_at.isoformat(),
        "last_run_at": schedule.last_run_at.isoformat() if schedule.last_run_at else None,
    }


# ---------- asking for a report (the API, and the scheduler) ----------


async def new_report(db: AsyncSession, person: User, *, kind: str = "clicks", fmt: str = "pdf",
                     workspace_id: int | None = None, workspace_name: str | None = None, starts_on: date | None = None,
                     ends_on: date | None = None, time_zone: str = "UTC", email_me: bool = True,
                     filters: dict | None = None, schedule_id: int | None = None, weekly: bool = False) -> Report:
    """Saves a queued report and its report.requested event in the caller's transaction. The caller commits: the
    row and the message are saved together, or neither is (FR-RP1, FR-MQ6). weekly: the person also asked for it
    every Monday (the audit log shows it)."""
    report = Report(company_id=person.company_id, requested_by=person.id, schedule_id=schedule_id,
                    scheduled=schedule_id is not None, kind=kind, format=fmt, workspace_id=workspace_id,
                    starts_on=starts_on, ends_on=ends_on, time_zone=time_zone, email_me=email_me, filters=filters or {},
                    status="queued", progress=0, attempts=0, created_at=now())
    db.add(report)
    await db.flush()  # its id, for the message
    await outbox.emit(db, REQUESTED, person.company_id, {
        "actor_id": person.id, "actor_name": person.full_name, "target": f"report:{report.id}",
        "report_id": report.id, "label": title(report, workspace_name), "kind": kind, "format": fmt,
        "workspace_id": workspace_id, "range": [starts_on.isoformat(), ends_on.isoformat()] if starts_on and ends_on else None,
        "requested_by": person.id, "scheduled": schedule_id is not None, "repeat_weekly": weekly,
    })
    return report


async def repeat(db: AsyncSession, person: User, workspace_id: int | None, fmt: str, email_me: bool,
                 time_zone: str) -> ReportSchedule:
    """"Repeat every Monday 08:00": the schedule for this workspace and format (a new one, or the one that's already
    there: asking twice keeps one)."""
    await db.execute(insert(ReportSchedule).values(
        company_id=person.company_id, user_id=person.id, workspace_id=workspace_id, format=fmt, email_me=email_me,
        time_zone=time_zone, next_run_at=next_monday_8(time_zone, now()),
    ).on_conflict_do_nothing(constraint="report_schedules_once"))
    return await db.scalar(select(ReportSchedule).where(
        ReportSchedule.user_id == person.id, ReportSchedule.format == fmt,
        ReportSchedule.workspace_id.is_(None) if workspace_id is None else ReportSchedule.workspace_id == workspace_id))


def next_monday_8(time_zone: str, after: datetime) -> datetime:
    """The first Monday 08:00 (where the person is) after this moment."""
    tz = ZoneInfo(time_zone)
    local = after.astimezone(tz)
    monday = local.date() + timedelta(days=(7 - local.weekday()) % 7)
    run = datetime.combine(monday, time(8), tzinfo=tz)
    if run <= local:
        run = datetime.combine(monday + timedelta(days=7), time(8), tzinfo=tz)
    return run.astimezone(timezone.utc)


def week_before(time_zone: str, at: datetime) -> tuple[date, date]:
    """The Monday-to-Sunday week before this moment, where the person is: what a Monday report covers."""
    today = at.astimezone(ZoneInfo(time_zone)).date()
    this_monday = today - timedelta(days=today.weekday())
    return this_monday - timedelta(days=7), this_monday - timedelta(days=1)


async def run_schedules(at: datetime | None = None) -> int:
    """The scheduler job (FR-RP6): this week's report for every schedule that's due, as if its person had asked;
    then the schedule moves on to next Monday. A schedule missed for weeks (worker stopped) runs once, not once per
    week. Several workers may run this: each due schedule is taken by one (SKIP LOCKED). Returns reports made."""
    at = at or now()
    made = 0
    async with SessionLocal() as db:
        companies = list(await db.scalars(text("SELECT snip_report_schedule_companies(:at)"), {"at": at}))
    for company_id in companies:
        async with SessionLocal() as db:
            await use_context(db, company_id, None, SYSTEM)
            due = (await db.scalars(select(ReportSchedule).where(ReportSchedule.next_run_at <= at)
                                    .order_by(ReportSchedule.id).limit(100).with_for_update(skip_locked=True)
                                    .options(selectinload(ReportSchedule.workspace)))).all()
            for schedule in due:
                person = await db.scalar(select(User).where(User.id == schedule.user_id).options(selectinload(User.role)))
                if person is not None and person.is_active and person.disabled_at is None and person.role.name in MAKERS:
                    starts_on, ends_on = week_before(schedule.time_zone, at)
                    await new_report(db, person, fmt=schedule.format, workspace_id=schedule.workspace_id,
                                     workspace_name=schedule.workspace.name if schedule.workspace else None,
                                     starts_on=starts_on, ends_on=ends_on, time_zone=schedule.time_zone,
                                     email_me=schedule.email_me, schedule_id=schedule.id)
                    made += 1
                # A person who can't make reports now (disabled, an admin) skips this week; the schedule stays.
                await db.execute(update(ReportSchedule).where(ReportSchedule.id == schedule.id)
                                 .values(last_run_at=at, next_run_at=next_monday_8(schedule.time_zone, at)))
            await db.commit()
    if made:
        log.info("Scheduler: made %d report(s)", made)
    return made


# ---------- building (the worker) ----------


class Progress:
    """The report's progress bar. Each move is its own short transaction, so the page sees it at once. If the
    person cancelled meanwhile, it raises Cancelled and the build stops where it is."""

    def __init__(self, company_id: int, report_id: int):
        self.company_id, self.report_id = company_id, report_id
        self.percent = 0  # the last one saved: the same percentage again isn't written

    async def _set(self, where, **values) -> bool:
        async with SessionLocal() as db:
            await use_context(db, self.company_id, None, SYSTEM)
            moved = (await db.execute(update(Report).where(Report.id == self.report_id, where).values(**values)
                                      .returning(Report.id))).first()
            await db.commit()
        return moved is not None

    async def start(self) -> None:
        """Running: one more try."""
        if not await self._set(Report.status.in_(WAITING), status="running", attempts=Report.attempts + 1, progress=5,
                               step="starting", error=None, next_try_at=None, started_at=now()):
            raise Cancelled
        self.percent = 5

    async def __call__(self, percent: int, step: str) -> None:
        if percent == self.percent:
            return
        if not await self._set(Report.status == "running", progress=percent, step=step[:60]):
            raise Cancelled
        self.percent = percent


async def build(db: AsyncSession, event: Event) -> None:
    """The work for one report.requested message (once per event: processed_events, consumer "reports"). db is the
    worker's transaction, as "system" in the event's company; it commits when this returns."""
    if event.type != REQUESTED:
        return
    report = await db.scalar(select(Report).where(Report.id == event.payload.get("report_id"))
                             .options(selectinload(Report.workspace)))
    if report is None or report.status not in WAITING:
        return  # erased, cancelled, or already finished (an old copy of the message)
    progress = Progress(report.company_id, report.id)
    try:
        await progress.start()
        person = await db.scalar(select(User).where(User.id == report.requested_by)
                                 .options(selectinload(User.role), selectinload(User.company)))
        if person is None or not person.is_active or person.disabled_at is not None:
            raise ReportProblem("The person who asked for it can't sign in any more.")
        if person.role.name not in MAKERS:
            raise ReportProblem(f"A {person.role.name} can't make reports.")
        workspace_name = report.workspace.name if report.workspace else None
        size = await make_file(report, person, workspace_name, progress)
    except Cancelled:
        file_path(report).with_suffix(f".{report.format}.part").unlink(missing_ok=True)
        log.info("Report %s was cancelled; stopped", report.id)
        return

    finished = now()
    expires = finished + timedelta(days=config.REPORT_LINK_DAYS)
    done = (await db.execute(update(Report).where(Report.id == report.id, Report.status == "running").values(
        status="ready", progress=100, step=None, error=None, file_name=file_name(report, workspace_name),
        file_bytes=size, finished_at=finished, expires_at=expires).returning(Report.id))).first()
    if done is None:  # cancelled at the very last moment
        file_path(report).unlink(missing_ok=True)
        return
    await outbox.emit(db, READY, report.company_id, {
        "actor_id": None, "actor_name": None, "target": f"report:{report.id}",  # Snip did it, for the person below
        "report_id": report.id, "user_id": report.requested_by, "label": title(report, workspace_name),
        "kind": report.kind, "format": report.format, "file_bytes": size, "expires_at": expires.isoformat(),
        "email": report.email_me, "scheduled": report.scheduled,
    })
    log.info("Report %s ready: %s, %s", report.id, report.format, human_size(size))


async def make_file(report: Report, person: User, workspace_name: str | None, progress: Progress) -> int:
    """Reads what the report needs AS THE PERSON who asked (row-level security: only what they may see, FR-RP5),
    writes the file and returns its size in bytes."""
    path = file_path(report)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    part = path.with_suffix(f".{report.format}.part")
    async with SessionLocal() as reader:
        await use_person(reader, person)
        if report.workspace_id is not None and await reader.get(Workspace, report.workspace_id) is None:
            raise ReportProblem("You're not in this workspace any more.")
        if report.kind == "clicks" and report.format == "pdf":
            summary = await click_summary(reader, report, person, workspace_name, progress)
            await progress(70, "building charts")
            part.write_bytes(await asyncio.to_thread(report_pdf.render, summary))  # a thread: the other consumers go on
        elif report.kind == "clicks":
            await write_clicks_csv(reader, report, part, progress)
        else:
            await progress(20, "reading the list")
            if report.kind == "links":
                f = report.filters or {}
                header, rows = LINKS_HEADER, await links_rows(reader, person, report.workspace_id, f.get("view", "all"),
                                                             f.get("q", ""), f.get("tag"), f.get("sort", "newest"),
                                                             config.REPORT_CSV_MAX_ROWS)
            else:
                header, rows = SHARED_HEADER, await shared_rows(reader, person)
            if len(rows) > config.REPORT_CSV_MAX_ROWS:
                raise ReportProblem(f"More than {config.REPORT_CSV_MAX_ROWS:,} links. Pick one workspace or search first.")
            await progress(70, "writing the file")
            with _csv_writer(part) as (_, writer):
                writer.writerow(header)
                writer.writerows([cell(v) for v in row] for row in rows)
    await progress(95, "saving the file")
    part.chmod(0o600)
    os.replace(part, path)  # all at once: a download never sees half a file
    return path.stat().st_size


class _csv_writer:
    """A CSV file Excel opens as UTF-8 (the BOM), with names like "Léa" and "₹" kept exactly."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.file = self.path.open("w", newline="", encoding="utf-8")
        self.file.write("\ufeff")
        return self.file, csv.writer(self.file)

    def __exit__(self, *_):
        self.file.close()


def _bounds(report: Report, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """From the first day's midnight to the midnight after the last day, where the person is."""
    return (datetime.combine(report.starts_on, time(), tzinfo=tz),
            datetime.combine(report.ends_on + timedelta(days=1), time(), tzinfo=tz))


def _covered(report: Report):
    """The links the report covers: every link the person can see (row-level security), or one workspace's.
    Links in Trash are left out, as on the Links page."""
    links = select(Link.id).where(Link.deleted_at.is_(None))
    return links.where(Link.workspace_id == report.workspace_id) if report.workspace_id is not None else links


async def click_summary(db: AsyncSession, report: Report, person: User, workspace_name: str | None,
                        progress: Progress) -> report_pdf.ClickSummary:
    """The PDF's numbers. Counts leave out link-preview bots, as the stats pages do (services/links/stats.py)."""
    tz = ZoneInfo(report.time_zone)
    since, until = _bounds(report, tz)
    covered = _covered(report)
    in_days = Click.link_id.in_(covered) & (Click.at >= since) & (Click.at < until)
    human = in_days & Click.is_bot.is_(False)

    await progress(15, "counting clicks")
    clicks, visitors, bots = (await db.execute(select(
        func.count().filter(Click.is_bot.is_(False)), func.count(distinct(Click.ip_hash)).filter(Click.is_bot.is_(False)),
        func.count().filter(Click.is_bot.is_(True))).where(in_days))).one()
    await progress(30, "counting clicks per day")
    day = func.date(func.timezone(tz.key, Click.at))  # the click's date where the person is
    by_day = dict((await db.execute(select(day, func.count()).where(human).group_by(day))).all())
    days = (report.ends_on - report.starts_on).days + 1
    per_day = [(d, by_day.get(d, 0)) for d in (report.starts_on + timedelta(days=i) for i in range(days))]

    await progress(40, "finding the top links")
    per_link = (select(Click.link_id, func.count().label("clicks"), func.count(distinct(Click.ip_hash)).label("visitors"))
                .where(human).group_by(Click.link_id).subquery())
    top = (await db.execute(
        select(Link.code, Link.title, Workspace.name, per_link.c.clicks, per_link.c.visitors)
        .join(per_link, per_link.c.link_id == Link.id).outerjoin(Workspace, Workspace.id == Link.workspace_id)
        .order_by(per_link.c.clicks.desc(), Link.id).limit(TOP_LINKS))).all()
    links_clicked = await db.scalar(select(func.count()).select_from(per_link))
    links_total = await db.scalar(select(func.count()).select_from(covered.subquery()))

    await progress(55, "counting sources, devices and countries")

    async def top_of(column) -> list[tuple[str, int]]:
        rows = await db.execute(select(column, func.count()).where(human).group_by(column)
                                .order_by(func.count().desc(), column).limit(TOP))
        return [(name or "Unknown", n) for name, n in rows.all()]

    return report_pdf.ClickSummary(
        scope=scope_text(report.workspace_id, workspace_name), days=days_text(report.starts_on, report.ends_on),
        time_zone=tz.key, company=person.company.name, made_for=person.full_name,
        made_at=now().astimezone(tz).strftime("%d %b %Y, %H:%M"), clicks=clicks, visitors=visitors, bots=bots,
        links_total=links_total, links_clicked=links_clicked, per_day=per_day,
        top_links=[(short_url(code), link_title or "", ws or "Shared with you", n, v) for code, link_title, ws, n, v in top],
        sources=await top_of(Click.referrer), devices=await top_of(Click.device), countries=await top_of(Click.country),
    )


async def write_clicks_csv(db: AsyncSession, report: Report, part: Path, progress: Progress) -> None:
    """Every click by a person, oldest first: time (where the person is), short link, title, workspace, source,
    device, country. Never the IP hash: a file travels further than a screen. Read in pieces, so even 500,000 rows
    never sit in memory at once."""
    tz = ZoneInfo(report.time_zone)
    since, until = _bounds(report, tz)
    human = Click.link_id.in_(_covered(report)) & (Click.at >= since) & (Click.at < until) & Click.is_bot.is_(False)
    await progress(15, "counting clicks")
    total = await db.scalar(select(func.count()).where(human))
    if total > config.REPORT_CSV_MAX_ROWS:
        raise ReportProblem(f"More than {config.REPORT_CSV_MAX_ROWS:,} clicks in those days. "
                            "Pick fewer days or one workspace.")
    query = (select(Click.at, Link.code, Link.title, Workspace.name, Click.referrer, Click.device, Click.country)
             .join(Link, Link.id == Click.link_id).outerjoin(Workspace, Workspace.id == Link.workspace_id)
             .where(human).order_by(Click.at, Click.id).execution_options(yield_per=5000))
    written = 0
    with _csv_writer(part) as (_, writer):
        writer.writerow(CLICKS_HEADER)
        result = await db.stream(query)
        async for rows in result.partitions():
            writer.writerows([cell(v) for v in (at.astimezone(tz).isoformat(timespec="seconds"), short_url(code),
                                                link_title, ws or "Shared with you", source, device, country or "")]
                             for at, code, link_title, ws, source, device, country in rows)
            written += len(rows)
            await progress(20 + 70 * written // max(total, 1), f"writing clicks ({written:,} of {total:,})")


# ---------- a failed try ----------


async def on_failure(event: Event, attempt: int, error: BaseException, wait: int | None) -> None:
    """After a failed try, once the message is safe in its retry queue or the .dlq: the report waits for its next
    try (queued again, with when), or, after the last one, is failed and its person told (report.failed)."""
    if event.type != REQUESTED:
        return
    reason = str(error) if isinstance(error, ReportProblem) else "Something went wrong while building it."
    async with SessionLocal() as db:
        await use_context(db, event.company_id, None, SYSTEM)
        report = await db.scalar(select(Report).where(Report.id == event.payload.get("report_id"),
                                                      Report.status.in_(WAITING)).options(selectinload(Report.workspace)))
        if report is None:
            return  # cancelled or gone meanwhile: nothing to say
        if wait is not None:
            await db.execute(update(Report).where(Report.id == report.id).values(
                status="queued", progress=0, step=None, error=reason, next_try_at=now() + timedelta(seconds=wait)))
        else:
            await db.execute(update(Report).where(Report.id == report.id).values(
                status="failed", step=None, error=reason, next_try_at=None, finished_at=now()))
            await outbox.emit(db, FAILED, report.company_id, {
                "actor_id": None, "actor_name": None, "target": f"report:{report.id}", "report_id": report.id,
                "user_id": report.requested_by, "label": title(report, report.workspace.name if report.workspace else None),
                "attempts": report.attempts, "reason": reason,
            })
        await db.commit()
    if wait is None:
        log.error("Report %s failed for good after %d tries: %s", event.payload.get("report_id"), attempt, error)


async def consume(stop: asyncio.Event) -> None:
    """The worker's report consumer, until `stop` is set. One report at a time (PRD: prefetch 1)."""
    await rabbit.consume(QUEUE, CONSUMER, build, stop, prefetch=1, on_failure=on_failure)


# ---------- the clean-up job ----------


async def clean_up(db: AsyncSession, at: datetime | None = None) -> int:
    """In one company, as "system" (services/cleanup.py): deletes the files of reports whose 7 days are over (they
    become "expired"), reports older than REPORTS_KEEP_DAYS with their files, files whose report is gone, and fails
    reports that have waited for a day. Returns how many files and rows it removed or changed."""
    at = at or now()
    count = 0
    for report in (await db.scalars(select(Report).where(Report.status == "ready", Report.expires_at <= at))).all():
        file_path(report).unlink(missing_ok=True)
        count += 1
    await db.execute(update(Report).where(Report.status == "ready", Report.expires_at <= at).values(status="expired"))
    old = (await db.execute(delete(Report).where(Report.created_at < at - timedelta(days=config.REPORTS_KEEP_DAYS))
                            .returning(Report.id, Report.company_id, Report.format))).all()
    for report_id, company_id, fmt in old:
        (config.REPORTS_DIR / str(company_id) / f"{report_id}.{fmt}").unlink(missing_ok=True)
    count += len(old)
    count += (await db.execute(update(Report).where(Report.status.in_(WAITING), Report.created_at < at - STUCK_AFTER)
                               .values(status="failed", step=None, next_try_at=None, finished_at=at,
                                       error="It waited too long to be built. Try again."))).rowcount
    count += await _forget_orphans(db, at)
    return count


async def _forget_orphans(db: AsyncSession, at: datetime) -> int:
    """Files in this company's folder with no report row (the person was deleted), and .part files an hour old (a
    build that died while writing)."""
    company = await db.scalar(text("SELECT snip_company()"))
    folder = config.REPORTS_DIR / str(company)
    if not folder.is_dir():
        return 0
    known = set(await db.scalars(select(Report.id)))
    removed = 0
    for path in folder.iterdir():
        number = path.name.split(".", 1)[0]
        stale_part = path.suffix == ".part" and path.stat().st_mtime < (at - timedelta(hours=1)).timestamp()
        if stale_part or (path.suffix in (".pdf", ".csv") and number.isdigit() and int(number) not in known):
            path.unlink(missing_ok=True)
            removed += 1
    return removed
