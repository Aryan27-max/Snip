"""Phase 21: reports built in the background (PRD AC17, AC18, FR-RP1–RP7).

  AC17    POST /reports answers 202 in under 200 ms; the report goes queued → running → ready; the file
          downloads; 7 days later the download answers 410 (the clock is moved, not waited for)
  AC18    a build that fails every time is tried 4 times (now, +30 s, +2 min, +10 min), then the report is failed
          and its message waits in reports.build.dlq; "Try again" asks anew
  FR-RP5  a report holds only what its person can see: a member their workspaces, a viewer their unexpired shares
  FR-RP6  "Repeat every Monday 08:00" makes last week's report each Monday
  FR-RP7  the Links and Shared-with-me lists as CSV, through the same pipeline

As in test_notifications.py, no worker runs: each test relays the outbox to the test vhost (snip_test) and runs
the real report consumer one message at a time; a retry queue is read "as if its wait were over".

The world (on top of tests/helpers.py: 1 Riya admin, 2 Meera coordinator, 3 Dev member): 6 Vik, a viewer.
Workspace 1 "Diwali Campaign 2026" (Meera, and Dev as a member) has Dev's links "sale" and "store"; workspace 2
"Board only" (Meera alone) has her link "board". "sale" is shared with Vik. The clicks are on the three days
before today in India.
"""

import asyncio
import csv
import io
import os
import shutil
import time
import uuid
from datetime import date, datetime, time as clock, timedelta, timezone
from zoneinfo import ZoneInfo

import aio_pika
import pytest
from sqlalchemy import select, update

import config
import database.db as db
import helpers
from database.models import Report
from database.tenant import SYSTEM, use_context
from helpers import api, as_app, as_user, one, sql
from routes.links.link_sharing import SHARED_HEADER
from routes.links.link_stats import LINKS_HEADER
from services.admin import report_pdf, reports
from services.messaging import rabbit
from services.notify import email_worker, mailer, notifications
from services.cleanup import remove_expired
from test_emails import depth
from test_notifications import broker, notices, relay, run, run_listeners  # noqa: F401 (broker is a fixture)

RIYA, MEERA, DEV, OLGA, INA, VIK = range(1, 7)
DIWALI, BOARD = 1, 2
IST = ZoneInfo("Asia/Kolkata")
YESTERDAY = datetime.now(IST).date() - timedelta(days=1)
FIRST = YESTERDAY - timedelta(days=2)
CLICKS = {"kind": "clicks", "format": "pdf", "workspace_id": DIWALI, "starts_on": FIRST.isoformat(),
          "ends_on": YESTERDAY.isoformat(), "time_zone": "Asia/Kolkata"}
LINKS: dict[str, int] = {}


def make_link(user: int, workspace: int, alias: str, title: str) -> int:
    made = api().post("/links", headers=as_user(user), json={"workspace_id": workspace, "alias": alias, "title": title,
                                                             "destination": f"https://acme.in/{alias}"})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def click(link_id: int, day: date, hour: int, minute: int = 0, *, ip: str = "a", source: str = "direct",
          device: str = "Android", country: str | None = "IN", bot: bool = False) -> None:
    """One click at this time in India (ip: one hex digit, standing for the visitor's fingerprint)."""
    sql("INSERT INTO clicks(company_id, link_id, at, referrer, device, country, ip_hash, is_bot) "
        "VALUES (1, :l, :at, :r, :d, :c, :h, :b)", l=link_id, at=datetime.combine(day, clock(hour, minute), tzinfo=IST),
        r=source, d=device, c=country, h=ip * 32, b=bot)


@pytest.fixture(autouse=True)
def world():
    sql("INSERT INTO users(company_id, role_id, full_name, email, is_active) VALUES (1, 4, 'Vik Rao', 'vik@sniptest.in', true)")
    for name, members in [("Diwali Campaign 2026", [{"user_id": DEV, "role": "member"}]), ("Board only", [])]:
        made = api().post("/workspaces", headers=as_user(MEERA), json={"name": name, "members": members})
        assert made.status_code == 201, made.text
    LINKS.update(sale=make_link(DEV, DIWALI, "sale", "Diwali Sale ₹999"), store=make_link(DEV, DIWALI, "store", "Store locator"),
                 board=make_link(MEERA, BOARD, "board", "Board deck"))
    shared = api().post(f"/links/{LINKS['sale']}/shares", headers=as_user(MEERA), json={"user_id": VIK, "days": 7})
    assert shared.status_code == 200, shared.text

    sale, second = LINKS["sale"], FIRST + timedelta(days=1)
    click(sale, FIRST, 10, ip="a", source="instagram")
    click(sale, FIRST, 10, ip="b", source="instagram", device="iOS")
    click(sale, FIRST, 10, ip="a", source="google")
    click(sale, FIRST, 10, 5, ip="0", bot=True)  # a link preview: a bot, not a click
    click(sale, second, 23, 30, ip="c", device="Windows", country="US")
    click(sale, second, 23, 30, ip="d", device="Windows", country="US")
    click(sale, YESTERDAY, 0, 15, ip="a", source="whatsapp.com", device="macOS", country=None)  # the day before, in UTC
    click(sale, FIRST - timedelta(days=1), 23, 59, ip="e")  # before the first day: not in the report
    click(LINKS["board"], second, 12, ip="1")
    click(LINKS["board"], second, 12, ip="2")


@pytest.fixture(autouse=True)
def no_report_files():
    """Report ids start at 1 in every test: each one starts with an empty REPORTS_DIR."""
    shutil.rmtree(config.REPORTS_DIR, ignore_errors=True)
    yield
    shutil.rmtree(config.REPORTS_DIR, ignore_errors=True)


@pytest.fixture
def summaries(monkeypatch):
    """Every ClickSummary the worker draws a PDF from, with the report's row as it was then (status, progress, step)."""
    seen = []
    original = reports.click_summary

    async def watching(session, report, person, name, progress):
        summary = await original(session, report, person, name, progress)
        async with db.SessionLocal() as check:
            await use_context(check, report.company_id, None, SYSTEM)
            state = (await check.execute(select(Report.status, Report.progress, Report.step)
                                         .where(Report.id == report.id))).one()
        seen.append((summary, tuple(state)))
        return summary

    monkeypatch.setattr(reports, "click_summary", watching)
    return seen


# ---------- small tools ----------


def ask(user: int = DEV, **body) -> dict:
    response = api().post("/reports", headers=as_user(user), json={**CLICKS, **body})
    assert response.status_code == 202, response.text
    return response.json()


def refused(user: int = DEV, **body) -> tuple[int, str]:
    response = api().post("/reports", headers=as_user(user), json={**CLICKS, **body})
    return response.status_code, response.json().get("error")


def mine(user: int = DEV) -> dict:
    response = api().get("/reports", headers=as_user(user))
    assert response.status_code == 200, response.text
    return response.json()


def download(report_id: int, user: int = DEV):
    return api().get(f"/reports/{report_id}/download", headers=as_user(user))


def row(report_id: int):
    [found] = sql("SELECT status, progress, step, attempts, error, next_try_at, file_name, file_bytes, finished_at, "
                  "expires_at FROM reports WHERE id = :i", i=report_id)
    return found


async def _handle(from_queue: str) -> str | None:
    channel = await (await rabbit.connection()).channel(publisher_confirms=True)
    try:
        message = await (await channel.get_queue(from_queue, ensure=False)).get(no_ack=False, fail=False)
        if message is None:
            return None
        return await rabbit.handle(channel, reports.QUEUE, reports.CONSUMER, reports.build, message, reports.on_failure)
    finally:
        await channel.close()


def build_next(from_queue: str = reports.QUEUE.name) -> str | None:
    """The report worker's handling of the next message in from_queue (reports.build, or a retry queue as if its
    wait were over): handle()'s outcome, or None if the queue is empty."""
    return run(lambda: _handle(from_queue))


def build_all() -> list[str]:
    """Relays the outbox, then builds every report waiting in reports.build."""
    relay()
    outcomes = []
    while (outcome := build_next()) is not None:
        outcomes.append(outcome)
    return outcomes


def csv_rows(response) -> list[list[str]]:
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


# ---------- AC17: 202 at once; queued → running → ready; download; 410 after 7 days ----------


def test_ac17_asking_answers_202_at_once_then_it_is_built_and_downloads_until_7_days_later(broker, summaries, monkeypatch):
    ask(email_me=False)  # a first request warms the app up (code loading, pools)
    headers = as_user(DEV)
    started = time.perf_counter()
    response = api().post("/reports", headers=headers, json=CLICKS)
    elapsed = time.perf_counter() - started
    assert response.status_code == 202 and elapsed < 0.2, (response.status_code, f"{elapsed * 1000:.0f} ms")
    made = response.json()
    assert (made["status"], made["progress"], made["position"], made["can_cancel"]) == ("queued", 0, 2, True)
    assert made["title"] == f"Diwali Campaign 2026 · {reports.days_text(FIRST, YESTERDAY)}"
    [requested] = [e for e in helpers.outbox_events("report.requested") if e.payload["report_id"] == made["id"]]
    assert (requested.payload["requested_by"], requested.payload["label"]) == (DEV, made["title"])

    assert build_all() == ["done", "done"]
    assert summaries[1][1] == ("running", 55, "counting sources, devices and countries")  # mid-build, as the page sees it
    page = mine()["reports"][0]  # newest first
    assert (page["id"], page["status"], page["progress"], page["attempts"], page["can_download"]) == (made["id"], "ready", 100, 1, True)
    finished, expires = datetime.fromisoformat(page["finished_at"]), datetime.fromisoformat(page["expires_at"])
    assert expires - finished == timedelta(days=config.REPORT_LINK_DAYS)
    assert len(helpers.outbox_events("report.ready")) == 2

    file = download(made["id"])
    assert file.status_code == 200 and file.content.startswith(b"%PDF-") and b"%%EOF" in file.content[-32:]
    assert (file.headers["content-type"], file.headers["cache-control"]) == ("application/pdf", "no-store")
    assert file.headers["content-disposition"] == f'attachment; filename="snip-clicks-diwali-campaign-2026-{FIRST}-to-{YESTERDAY}.pdf"'
    assert len(file.content) == page["file_bytes"]

    monkeypatch.setattr(reports, "now", lambda: expires - timedelta(seconds=1))  # the clock moves, nobody waits
    assert download(made["id"]).status_code == 200  # the 7th day: still there
    monkeypatch.setattr(reports, "now", lambda: expires)
    gone = download(made["id"])
    assert (gone.status_code, gone.json()["error"]) == (410, "REPORT_EXPIRED")
    assert gone.headers["cache-control"] == "no-store"  # Chrome would keep a 410 forever, for whoever signs in next
    later = mine()["reports"][0]
    assert (later["status"], later["can_download"], later["file_name"]) == ("expired", False, None)


def test_the_report_counts_people_not_bots_on_the_days_where_the_person_is(broker, summaries):
    ask()
    assert build_all() == ["done"]
    [(s, _)] = summaries
    assert (s.clicks, s.visitors, s.bots, s.links_total, s.links_clicked) == (6, 4, 1, 2, 1)
    assert s.per_day == [(FIRST, 3), (FIRST + timedelta(days=1), 2), (YESTERDAY, 1)]  # 00:15 in India is still the day before in UTC
    assert s.top_links == [("http://localhost:8000/sale", "Diwali Sale ₹999", "Diwali Campaign 2026", 6, 4)]
    assert s.sources == [("direct", 2), ("instagram", 2), ("google", 1), ("whatsapp.com", 1)]
    assert s.devices == [("Android", 2), ("Windows", 2), ("iOS", 1), ("macOS", 1)]
    assert s.countries == [("IN", 3), ("US", 2), ("Unknown", 1)]
    assert (s.scope, s.company, s.made_for, s.time_zone) == ("Diwali Campaign 2026", "Snip Test Co", "Dev Mehta", "Asia/Kolkata")


def test_the_page_shows_each_reports_progress_and_place_in_line():
    first, second = ask(), ask(MEERA)
    assert (first["position"], second["position"]) == (1, 2)  # one queue for everyone: only a number is shown
    sql("UPDATE reports SET status = 'running', progress = 62, step = 'building charts' WHERE id = :i", i=first["id"])
    page = mine()
    [report] = page["reports"]
    assert (report["status"], report["progress"], report["step"], report["position"], report["can_cancel"]) == (
        "running", 62, "building charts", None, True)
    assert (page["waiting"], page["max_waiting"], page["link_days"]) == (1, 5, 7)
    assert mine(MEERA)["reports"][0]["position"] == 1  # the running one isn't in line any more


# ---------- FR-RP5: only what its person can see ----------


def test_fr_rp5_a_report_holds_only_what_its_person_can_see(broker, summaries):
    ask(DEV, workspace_id=None)
    ask(MEERA, workspace_id=None)
    ask(VIK, workspace_id=None)
    assert build_all() == ["done", "done", "done"]
    dev, meera, vik = [s for s, _ in summaries]
    assert (dev.clicks, dev.links_total, dev.scope) == (6, 2, "All your workspaces")  # not Meera's "Board only"
    assert (meera.clicks, meera.links_total, meera.links_clicked) == (8, 3, 2)  # a coordinator: every workspace
    assert (vik.clicks, vik.links_total) == (6, 1)  # the one link shared with him …
    assert vik.top_links[0][2] == "Shared with you"  # … in a workspace he isn't in

    sql("UPDATE link_shares SET created_at = now() - interval '8 days', expires_at = now() - interval '1 second'")
    assert api().delete(f"/links/{LINKS['store']}", headers=as_user(DEV)).status_code in (200, 204)  # to Trash
    ask(VIK, workspace_id=None)
    ask(DEV, workspace_id=None)
    assert build_all() == ["done", "done"]
    assert (summaries[3][0].clicks, summaries[3][0].links_total) == (0, 0)  # his share ended: nothing left to see
    assert summaries[4][0].links_total == 1  # links in Trash are left out


def test_a_report_is_only_of_their_own_workspaces_and_never_for_admins():
    assert refused(DEV, workspace_id=BOARD) == (404, "WORKSPACE_NOT_FOUND")  # a workspace he isn't in
    assert refused(VIK, workspace_id=DIWALI) == (404, "WORKSPACE_NOT_FOUND")
    assert refused(RIYA) == (403, "FORBIDDEN_ROLE")  # admins run the company, not its links
    meera = ask(MEERA, workspace_id=BOARD)
    assert mine(DEV)["reports"] == []  # each person sees only their own reports
    assert download(meera["id"], DEV).status_code == 404
    assert api().post(f"/reports/{meera['id']}/cancel", headers=as_user(DEV)).status_code == 404


# ---------- AC18: 4 tries, then failed and dead-lettered; FR-RP4 ----------


async def _dead_reason(queue: str) -> str | None:
    channel = await (await rabbit.connection()).channel()
    try:
        message = await (await channel.get_queue(queue, ensure=False)).get(no_ack=False, fail=False)
        if message is None:
            return None
        await message.nack(requeue=True)  # only looking
        return str(message.headers.get("x-failure-reason"))
    finally:
        await channel.close()


def test_ac18_a_build_that_keeps_failing_is_tried_4_times_then_failed_and_dead_lettered(broker, monkeypatch):
    async def broken(*args):
        raise OSError("disk on fire")

    monkeypatch.setattr(reports, "make_file", broken)
    made = ask()
    relay()
    outcomes, waits = [], []
    for source in [reports.QUEUE.name, *reports.QUEUE.retry_queues]:  # each retry queue as if its wait were over
        before = datetime.now(timezone.utc)
        outcomes.append(build_next(source))
        state = row(made["id"])
        waits.append(round((state.next_try_at - before).total_seconds()) if state.next_try_at else None)
        assert state.attempts == len(outcomes) and state.error == "Something went wrong while building it."
    assert outcomes == ["retry", "retry", "retry", "dead"]
    assert waits == [30, 120, 600, None]  # FR-RP4: 30 s, 2 min, 10 min
    assert row(made["id"]).status == "failed"
    assert run(lambda: depth(reports.QUEUE.dlq)) == 1
    assert "disk on fire" in run(lambda: _dead_reason(reports.QUEUE.dlq))  # the full reason is for whoever looks

    [failed] = helpers.outbox_events("report.failed")
    assert (failed.payload["user_id"], failed.payload["attempts"], failed.payload["label"]) == (DEV, 4, made["title"])
    relay()
    run_listeners()
    assert notices(DEV) == [(DEV, "report.failed", f"Your report couldn't be made: {made['title']}")]
    page = mine()["reports"][0]
    assert (page["status"], page["attempts"], page["max_attempts"], page["can_download"], page["can_cancel"]) == (
        "failed", 4, 4, False, False)
    assert download(made["id"]).json()["error"] == "REPORT_NOT_READY"

    again = ask()  # "Try again": the same request, anew
    assert again["id"] != made["id"] and again["status"] == "queued"


def test_a_problem_trying_again_cant_fix_fails_at_once_with_its_reason(broker, monkeypatch):
    monkeypatch.setattr(config, "REPORT_CSV_MAX_ROWS", 2)
    made = ask(format="csv")
    assert build_all() == ["dead"]  # no retries
    assert (row(made["id"]).status, row(made["id"]).attempts) == ("failed", 1)
    assert row(made["id"]).error == "More than 2 clicks in those days. Pick fewer days or one workspace."

    other = ask()
    sql("UPDATE users SET is_active = false, disabled_at = now() WHERE id = :u", u=DEV)  # disabled after asking
    assert build_all() == ["dead"]
    assert row(other["id"]).error == "The person who asked for it can't sign in any more."


def test_the_same_message_twice_makes_one_file_and_one_ready_event(broker):
    made = ask()
    [event] = helpers.outbox_events("report.requested")
    relay()
    sql("UPDATE outbox SET published_at = NULL WHERE event_id = :e", e=event.event_id)  # the relay sends it again
    assert build_all() == ["done", "duplicate"]
    assert len(helpers.outbox_events("report.ready")) == 1 and row(made["id"]).attempts == 1
    assert sorted(os.listdir(config.REPORTS_DIR / "1")) == [f"{made['id']}.pdf"]
    assert oct((config.REPORTS_DIR / "1" / f"{made['id']}.pdf").stat().st_mode & 0o777) == "0o600"


# ---------- cancelling ----------


def test_a_waiting_report_can_be_cancelled_and_is_then_skipped(broker):
    made = ask()
    assert api().post(f"/reports/{made['id']}/cancel", headers=as_user(DEV)).status_code == 204
    again = api().post(f"/reports/{made['id']}/cancel", headers=as_user(DEV))
    assert (again.status_code, again.json()["error"]) == (409, "REPORT_NOT_WAITING")
    assert build_all() == ["done"]  # its message still comes; the report isn't built
    assert row(made["id"]).status == "cancelled" and not helpers.outbox_events("report.ready")
    assert not list(config.REPORTS_DIR.glob("*/*"))
    assert [e.payload["actor_id"] for e in helpers.outbox_events("report.cancelled")] == [DEV]  # the audit log hears it


def test_a_running_report_stops_at_its_next_step_when_cancelled(broker, monkeypatch):
    original = reports.click_summary

    async def cancelled_meanwhile(session, report, *args):
        async with db.SessionLocal() as other:  # the person presses Cancel while it's being built
            await use_context(other, report.company_id, DEV, "member")
            await other.execute(update(Report).where(Report.id == report.id).values(status="cancelled"))
            await other.commit()
        return await original(session, report, *args)

    monkeypatch.setattr(reports, "click_summary", cancelled_meanwhile)
    made = ask()
    assert build_all() == ["done"]
    assert row(made["id"]).status == "cancelled" and not helpers.outbox_events("report.ready")
    assert not list(config.REPORTS_DIR.glob("*/*"))  # no file, not even half of one


# ---------- asking: Idempotency-Key, checks, limits ----------


def test_the_same_idempotency_key_gives_the_same_report_not_a_second_one():
    key = {"Idempotency-Key": str(uuid.uuid4())}
    first = api().post("/reports", headers={**as_user(DEV), **key}, json=CLICKS)
    second = api().post("/reports", headers={**as_user(DEV), **key}, json=CLICKS)
    assert first.status_code == second.status_code == 202
    assert second.json()["id"] == first.json()["id"] and second.headers["Idempotent-Replayed"] == "true"
    assert one("SELECT count(*) FROM reports") == 1 and len(helpers.outbox_events("report.requested")) == 1
    reused = api().post("/reports", headers={**as_user(DEV), **key}, json={**CLICKS, "format": "csv"})
    assert (reused.status_code, reused.json()["error"]) == (422, "IDEMPOTENCY_KEY_REUSED")


@pytest.mark.parametrize("body, answer", [
    ({"time_zone": "Mars/Olympus"}, (400, "BAD_TIME_ZONE")),
    ({"starts_on": None}, (422, "REPORT_RANGE_INVALID")),
    ({"starts_on": YESTERDAY.isoformat(), "ends_on": FIRST.isoformat()}, (422, "REPORT_RANGE_INVALID")),
    ({"ends_on": (YESTERDAY + timedelta(days=2)).isoformat()}, (422, "REPORT_RANGE_INVALID")),  # tomorrow
    ({"starts_on": (YESTERDAY - timedelta(days=366)).isoformat()}, (422, "REPORT_RANGE_INVALID")),  # 367 days
    ({"kind": "links", "format": "pdf"}, (422, "REPORT_FORMAT_INVALID")),
    ({"kind": "shared", "format": "csv"}, (422, "REPORT_FORMAT_INVALID")),  # shares aren't picked by workspace
    ({"kind": "links", "format": "csv", "repeat_weekly": True}, (422, "REPORT_FORMAT_INVALID")),
    ({"kind": "pageviews"}, (400, "VALIDATION_ERROR")),
    ({"format": "xlsx"}, (400, "VALIDATION_ERROR")),
])
def test_impossible_reports_are_refused_before_they_are_queued(body, answer):
    assert refused(DEV, **body) == answer
    assert one("SELECT count(*) FROM reports") == 0 and not helpers.outbox_events("report.requested")


def test_a_year_is_the_most_one_report_covers():
    assert ask(starts_on=(YESTERDAY - timedelta(days=365)).isoformat())["status"] == "queued"  # 366 days


def test_five_waiting_reports_are_the_most_one_person_can_have():
    made = [ask() for _ in range(config.REPORTS_WAITING_MAX)]
    assert refused(DEV) == (429, "TOO_MANY_REPORTS")
    assert ask(MEERA)["status"] == "queued"  # the limit is per person
    assert api().post(f"/reports/{made[0]['id']}/cancel", headers=as_user(DEV)).status_code == 204
    assert ask()["status"] == "queued"
    assert mine()["waiting"] == 5


def test_downloads_answer_409_until_ready_and_410_once_the_file_is_gone(broker):
    made = ask()
    waiting = download(made["id"])
    assert (waiting.status_code, waiting.json()["error"]) == (409, "REPORT_NOT_READY")
    assert (download(999).status_code, download(999).json()["error"]) == (404, "REPORT_NOT_FOUND")
    assert waiting.headers["cache-control"] == download(999).headers["cache-control"] == "no-store"
    assert build_all() == ["done"]
    assert download(made["id"]).status_code == 200
    (config.REPORTS_DIR / "1" / f"{made['id']}.pdf").unlink()
    gone = download(made["id"])
    assert (gone.status_code, gone.json()["error"]) == (410, "REPORT_EXPIRED")


# ---------- FR-RP3: told in-app, and by (bulk) email if they asked ----------


def test_report_ready_tells_its_person_in_app_and_by_bulk_email_only_if_they_asked(broker):
    wanted, quiet = ask(email_me=True), ask(email_me=False)
    assert build_all() == ["done", "done"]
    relay()
    run_listeners()
    assert notices(DEV) == [(DEV, "report.ready", f"Your report is ready: {wanted['title']}")] * 2
    emails = [(event, priority) for event, priority in helpers.OUTBOX
              if event.payload["template"] == "notice" and event.payload["user_id"] == DEV]  # (Vik's is about his share)
    [(email, priority)] = emails  # only the report that asked for an email
    assert priority == email.payload["priority"] == 1  # bulk mail: after sign-in codes (9) and other notices (5)
    assert email_worker._priority(email.payload) == 1 and email_worker._priority({"template": "otp"}) == 9
    values = mailer.unseal(email.payload["sealed"])
    assert values["link"].endswith("/reports")  # sign in to download: no file link in an email
    assert mine()["reports"][0]["id"] == quiet["id"]
    audit = sql("SELECT actor_id, target, details->>'label' FROM audit_log WHERE event = 'report.requested' ORDER BY id")
    assert [tuple(r) for r in audit] == [(DEV, f"report:{wanted['id']}", wanted["title"]), (DEV, f"report:{quiet['id']}", quiet["title"])]


# ---------- FR-RP6: every Monday 08:00 ----------


def test_fr_rp6_repeat_every_monday_makes_last_weeks_report_each_monday():
    first = ask(repeat_weekly=True)
    schedule = first["schedule"]
    assert schedule["title"] == "Every Monday 08:00 · Diwali Campaign 2026 · PDF" and first["scheduled"] is False
    runs_at = datetime.fromisoformat(schedule["next_run_at"])
    local = runs_at.astimezone(IST)
    assert (local.weekday(), local.hour, local.minute) == (0, 8, 0) and runs_at > datetime.now(timezone.utc)
    assert ask(repeat_weekly=True)["schedule"]["id"] == schedule["id"]  # asking twice keeps one schedule

    assert asyncio.run(reports.run_schedules(runs_at - timedelta(minutes=1))) == 0  # not yet
    assert asyncio.run(reports.run_schedules(runs_at + timedelta(minutes=1))) == 1
    assert asyncio.run(reports.run_schedules(runs_at + timedelta(minutes=2))) == 0  # once per Monday
    [weekly] = sql("SELECT id, scheduled, starts_on, ends_on, format FROM reports WHERE schedule_id = :s", s=schedule["id"])
    monday = local.date()
    assert tuple(weekly)[1:] == (True, monday - timedelta(days=7), monday - timedelta(days=1), "pdf")  # Monday to Sunday
    [event] = [e for e in helpers.outbox_events("report.requested") if e.payload["report_id"] == weekly.id]
    assert event.payload["scheduled"] is True  # the same message as a person's: built like any other
    [page] = mine()["schedules"]
    assert datetime.fromisoformat(page["next_run_at"]) == runs_at + timedelta(days=7)

    sql("UPDATE users SET is_active = false, disabled_at = now() WHERE id = :u", u=DEV)
    assert asyncio.run(reports.run_schedules(runs_at + timedelta(days=7, minutes=1))) == 0  # disabled: skipped …
    assert one("SELECT next_run_at FROM report_schedules") == runs_at + timedelta(days=14)  # … and moved on


def test_a_weekly_report_can_be_stopped_by_its_person_only():
    made = ask(repeat_weekly=True)
    stop = f"/reports/schedules/{made['schedule']['id']}"
    assert api().delete(stop, headers=as_user(MEERA)).status_code == 404
    assert api().delete(stop, headers=as_user(DEV)).status_code == 204
    assert api().delete(stop, headers=as_user(DEV)).status_code == 404
    assert mine()["schedules"] == [] and mine()["reports"][0]["id"] == made["id"]  # its reports stay


def test_mondays_at_8_are_where_the_person_is():
    assert reports.next_monday_8("Asia/Kolkata", datetime(2026, 12, 23, 10, tzinfo=IST)) == datetime(2026, 12, 28, 8, tzinfo=IST)
    assert reports.next_monday_8("Asia/Kolkata", datetime(2026, 12, 28, 7, 59, tzinfo=IST)) == datetime(2026, 12, 28, 8, tzinfo=IST)
    assert reports.next_monday_8("Asia/Kolkata", datetime(2026, 12, 28, 8, tzinfo=IST)) == datetime(2027, 1, 4, 8, tzinfo=IST)
    new_york = ZoneInfo("America/New_York")  # its clocks move on Sunday 8 March 2026: 08:00 stays 08:00 there
    assert reports.next_monday_8("America/New_York", datetime(2026, 3, 6, 12, tzinfo=new_york)) == datetime(2026, 3, 9, 8, tzinfo=new_york)
    assert reports.week_before("Asia/Kolkata", datetime(2026, 12, 28, 8, tzinfo=IST)) == (date(2026, 12, 21), date(2026, 12, 27))


# ---------- FR-RP7: the lists as CSV, and the clicks CSV ----------


def test_fr_rp7_the_links_and_shared_lists_through_the_same_pipeline(broker):
    sql("UPDATE links SET title = '=HYPERLINK(\"https://evil.example\")' WHERE code = 'store'")
    links = ask(kind="links", format="csv", filters={"view": "all", "q": "", "sort": "title"})
    shared = ask(VIK, kind="shared", format="csv", workspace_id=None)
    assert build_all() == ["done", "done"]
    file = download(links["id"])
    assert file.headers["content-type"] == "text/csv; charset=utf-8" and links["title"] == "Links · Diwali Campaign 2026"
    on_screen = api().get("/links/export.csv", headers=as_user(DEV), params={"workspace_id": DIWALI, "sort": "title"})
    assert file.content == on_screen.content  # exactly what the Links page's own export gives
    rows = csv_rows(file)
    assert rows[0] == LINKS_HEADER
    assert {r[1] for r in rows[1:]} == {"'=HYPERLINK(\"https://evil.example\")", "Diwali Sale ₹999"}  # a formula stays text

    vik = csv_rows(download(shared["id"], VIK))
    assert vik[0] == SHARED_HEADER and [r[1] for r in vik[1:]] == ["Diwali Sale ₹999"]
    assert mine(VIK)["reports"][0]["title"] == "Links shared with you"


def test_the_clicks_csv_has_every_click_by_a_person_in_their_time_and_no_ip_hash(broker):
    made = ask(format="csv")
    assert build_all() == ["done"]
    file = download(made["id"])
    assert file.content.startswith("\ufeff".encode())  # Excel reads it as UTF-8 (₹ stays ₹)
    rows = csv_rows(file)
    assert rows[0] == reports.CLICKS_HEADER and len(rows) == 1 + 6  # people only, the chosen days only
    assert rows[1] == [f"{FIRST}T10:00:00+05:30", "http://localhost:8000/sale", "Diwali Sale ₹999", "Diwali Campaign 2026",
                       "instagram", "Android", "IN"]
    assert rows[-1][0] == f"{YESTERDAY}T00:15:00+05:30" and rows[-1][6] == ""
    assert not any("a" * 32 in "".join(r) for r in rows)  # no visitor fingerprints in a file
    assert file.headers["content-disposition"].endswith(f'-{FIRST}-to-{YESTERDAY}.csv"')


# ---------- the clean-up job ----------


def test_cleanup_deletes_files_after_7_days_rows_after_30_strays_and_fails_stuck_reports(broker, monkeypatch):
    ready = ask()
    assert build_all() == ["done"]
    folder = config.REPORTS_DIR / "1"
    path = folder / f"{ready['id']}.pdf"
    stuck, old = ask(), ask()
    sql("UPDATE reports SET created_at = now() - interval '2 days' WHERE id = :i", i=stuck["id"])
    sql("UPDATE reports SET created_at = now() - interval '31 days', status = 'failed' WHERE id = :i", i=old["id"])
    (folder / f"{old['id']}.pdf").write_bytes(b"x")
    stray, fresh_part, old_part = folder / "999.pdf", folder / "998.pdf.part", folder / "997.csv.part"
    for file in (stray, fresh_part, old_part):
        file.write_bytes(b"x")
    os.utime(old_part, (time.time() - 7200, time.time() - 7200))  # a build that died while writing, 2 hours ago

    asyncio.run(remove_expired())
    assert path.exists()  # within its 7 days
    assert not stray.exists() and not old_part.exists() and fresh_part.exists()  # a fresh .part may still be written
    assert (row(stuck["id"]).status, row(stuck["id"]).error) == ("failed", "It waited too long to be built. Try again.")
    assert one("SELECT count(*) FROM reports WHERE id = :i", i=old["id"]) == 0 and not (folder / f"{old['id']}.pdf").exists()

    expires = row(ready["id"]).expires_at
    monkeypatch.setattr(reports, "now", lambda: expires + timedelta(seconds=1))
    assert asyncio.run(remove_expired())["reports"] >= 1
    assert not path.exists() and row(ready["id"]).status == "expired"


# ---------- RabbitMQ, the database, the PDF ----------


async def _exists(name: str) -> bool:
    channel = await (await rabbit.connection()).channel()
    try:
        await channel.declare_queue(name, passive=True)
        return True
    except aio_pika.exceptions.ChannelNotFoundEntity:
        return False
    finally:
        if not channel.is_closed:
            await channel.close()


def test_the_queues_reports_use(broker):
    assert reports.QUEUE.bindings == ((rabbit.EVENTS, "report.requested"),) and reports.TRIES == 4
    assert reports.QUEUE.retry_queues == ["reports.build.retry.30s", "reports.build.retry.2m", "reports.build.retry.10m"]
    assert {"report.ready", "report.failed"} <= {key for _, key in notifications.QUEUE.bindings}
    old = "reports.build.retry.5s"  # Phases 15–20 declared it; this version doesn't use it

    async def steps():
        channel = await (await rabbit.connection()).channel(publisher_confirms=True)
        await channel.declare_queue(old, durable=True)
        await rabbit.declare_topology()
        deleted_when_empty = not await _exists(old)
        await channel.declare_queue(old, durable=True)
        await channel.default_exchange.publish(aio_pika.Message(b"{}"), routing_key=old)
        await rabbit.declare_topology()
        kept_while_it_holds_a_message = await _exists(old)
        await channel.queue_delete(old)
        await channel.close()
        return deleted_when_empty, kept_while_it_holds_a_message

    assert run(steps) == (True, True)


def test_the_database_lets_a_person_only_cancel_their_own_waiting_report():
    dev, meera = ask(), ask(MEERA)
    as_dev = {"company": 1, "user": DEV, "role": "member"}
    assert [r[0] for r in as_app("SELECT id FROM reports", **as_dev)] == [dev["id"]]
    with pytest.raises(Exception, match="row-level security"):
        as_app("UPDATE reports SET status = 'ready', expires_at = now() WHERE id = :i", i=dev["id"], **as_dev)
    with pytest.raises(Exception, match="permission denied"):
        as_app("UPDATE reports SET requested_by = :m WHERE id = :i", m=MEERA, i=dev["id"], **as_dev)
    with pytest.raises(Exception, match="row-level security"):
        as_app("INSERT INTO reports(requested_by, format, starts_on, ends_on) VALUES (:m, 'pdf', current_date, current_date)",
               m=MEERA, **as_dev)
    assert as_app("UPDATE reports SET status = 'cancelled' WHERE id = :i", i=meera["id"], **as_dev) == 0  # not his
    assert as_app("DELETE FROM reports", **as_dev) == 0  # only the system deletes
    assert as_app("UPDATE reports SET status = 'cancelled' WHERE id = :i", i=dev["id"], **as_dev) == 1
    assert one("SELECT snip_reports_ahead(:i)", i=meera["id"]) == 0  # the cancelled one is no longer ahead


def test_the_pdf_draws_whatever_people_typed_as_plain_text():
    s = report_pdf.ClickSummary(
        scope="<b>Diwali</b> & ₹ हिंदी", days="1 Dec 2026 – 28 Feb 2027", time_zone="Asia/Kolkata", company="Snip Test Co",
        made_for="Léa", made_at="22 Dec 2026, 10:30", clicks=3, visitors=2, bots=1, links_total=2, links_clicked=1,
        per_day=[(date(2026, 12, 3) + timedelta(days=i), i % 3) for i in range(90)],
        top_links=[("http://localhost:8000/x", "<script>alert(1)</script>" * 5, "W", 3, 2)],
        sources=[("direct", 3)], devices=[("iOS", 3)], countries=[("IN", 3)])
    pdf = report_pdf.render(s)
    assert pdf.startswith(b"%PDF-") and b"%%EOF" in pdf[-32:]
    assert report_pdf.pdf_text("Léa ₹999 हिंदी 🎉") == "Léa ?999 ????? ?"  # Helvetica has no Hindi, ₹ or emoji
    heading, points = report_pdf.points_to_draw(s.per_day)  # 90 days: one bar per week
    assert heading.startswith("Clicks per week") and points[0][0] == date(2026, 12, 3)  # named by its first day here
    assert sum(n for _, n in points) == sum(n for _, n in s.per_day)


def test_report_names():
    assert reports.days_text(date(2026, 12, 5), date(2026, 12, 5)) == "5 Dec 2026"
    assert reports.days_text(date(2026, 12, 1), date(2026, 12, 18)) == "1–18 Dec 2026"
    assert reports.days_text(date(2026, 11, 25), date(2026, 12, 3)) == "25 Nov – 3 Dec 2026"
    assert reports.days_text(date(2025, 12, 25), date(2027, 1, 3)) == "25 Dec 2025 – 3 Jan 2027"
    assert reports.human_size(6_442) == "6 KB" and reports.human_size(2_400_000) == "2.4 MB"
