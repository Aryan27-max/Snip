"""The background worker: jobs that must never slow a request down.

Run it next to the API:   .venv/bin/python -m worker        (Ctrl+C stops it cleanly)

Each job runs again every few seconds, forever. A job that fails is logged and simply tried again next
time; one broken job never stops the others.

Jobs:
  heartbeat     tells /health the worker is alive
  outbox relay  every OUTBOX_RELAY_SECONDS (0.5): sends the events requests saved in the outbox table to
                RabbitMQ, then marks them sent (services/messaging/outbox.py, FR-MQ6). Without it, events wait in the table
  save clicks   the click writer: reads clicks from Kafka and saves them in Postgres, up to 200 per INSERT,
                committing its place in Kafka only after Postgres has them (services/links/clicks.py, ClickWriter).
                Without it clicks wait in Kafka (/health "click_queue" shows how many). In postgres mode the
                redirect saves clicks itself and the topic stays empty.
  cleanup       deletes ended sessions, expired codes, old rate-limit windows, old "already handled"
                marks (processed_events), sent outbox rows, report files after their 7 days (and the reports
                after 30), and, as a safety net, links in Trash for 31+ days whose erase message never arrived
                (services/cleanup.py)
  weekly reports  every REPORT_SCHEDULE_SECONDS (60): makes the reports of "Repeat every Monday 08:00" that are
                due, as if each person had asked (services/admin/reports.py run_schedules, FR-RP6)
  system health   every HEALTH_SAMPLE_SECONDS (10): reads every queue from RabbitMQ's management API and the
                click lag from Kafka, keeps the last hour in Redis for the System health page, and tells the
                operator's admins when a dead letter appears or a queue keeps growing for 5 minutes
                (services/admin/system_health.py, FR-OPS1, OPS2). One worker samples at a time

Consumers (they wait for messages instead of running every few seconds):
  emails        takes email.send from RabbitMQ (sign-in codes first), sends over SMTP, logs each attempt in
                email_log, retries at +10 s, +1 min, +10 min, then email.send.dlq (services/notify/email_worker.py).
                Without it, emails wait in RabbitMQ.
  trash erase   takes trash.erase: a link's 30 days in Trash are over → erase it, unless it was restored
                (services/messaging/delayed.py, FR-DJ1)
  delayed jobs  takes later.due: reminders hop down the wait ladder until due, then, if still true, go out
                as share.expiring / invite.expiring (FR-DJ2, DJ3)
  notifications takes notify.inapp: who should hear about the event, and how (in-app and/or email, as each
                person chose) (services/notify/notifications.py, FR-N1, N2)
  audit         takes audit.write (every event): one row in audit_log per event (services/admin/audit.py)
  reports       takes reports.build, one at a time: builds the PDF or CSV as the person who asked, then
                report.ready; retries at +30 s, +2 min, +10 min, then failed and reports.build.dlq
                (services/admin/reports.py, FR-RP2–RP4)

Every consumer does its work once per event, however often RabbitMQ delivers it (processed_events, AC19).
On start it also declares RabbitMQ's queues and Kafka's topics (services/messaging/brokers.py), like the API.
"""

import asyncio
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import config
from database.redis import HEARTBEAT_KEY, HEARTBEAT_SECONDS, close_redis, redis
from middleware.logs import get_logger, setup_logging
from services.admin import audit, reports, system_health
from services.messaging import delayed, outbox
from services.notify import email_worker, notifications
from services.cleanup import remove_expired
from services.links.clicks import ClickWriter
from services.messaging.brokers import prepare
from services.messaging.rabbit import close_rabbit

log = get_logger("worker")

FAILED_PAUSE_SECONDS = 5  # after a job fails, wait at least this long before running it again


@dataclass(frozen=True)
class Job:
    name: str
    every_seconds: float
    run: Callable[[], Awaitable[None]]


async def heartbeat() -> None:
    """Writes the time to Redis with a short expiry. If the worker stops, the key vanishes on its own."""
    await redis().set(HEARTBEAT_KEY, int(time.time()), ex=HEARTBEAT_SECONDS * 3)


async def relay() -> None:
    """Sends the outbox's waiting events. A full batch means more may be waiting: go again at once."""
    while await outbox.relay_once() >= outbox.BATCH:
        pass


async def cleanup() -> None:
    counts = await remove_expired()
    if any(counts.values()):
        log.info("Cleaned up: %s", ", ".join(f"{count} {name}" for name, count in counts.items() if count))


async def watch_queues() -> None:
    """System health (Phase 22): one sample of every queue, kept for the page's chart; warnings told to the admins."""
    await system_health.watch()


async def weekly_reports() -> None:
    """Makes the weekly reports that are due (each is then built by the reports consumer)."""
    await reports.run_schedules()


class SaveClicks:
    """The click writer as a job: started once (it joins the Kafka group), then one batch per run. A batch read
    waits up to a second for clicks, so running it back to back doesn't spin. If Kafka is down at start, it's
    tried again on the next run."""

    def __init__(self) -> None:
        self.writer: ClickWriter | None = None

    async def __call__(self) -> None:
        if self.writer is None:
            writer = ClickWriter()
            try:
                await writer.start()
            except Exception:
                await writer.stop()
                raise
            self.writer = writer
        handled = await self.writer.run_once()
        if handled:
            log.info("Saved a batch of %d click(s) from Kafka", handled)

    async def close(self) -> None:
        if self.writer is not None:
            await self.writer.stop()  # leaves the group, so another worker takes its partitions at once
            self.writer = None


save_clicks = SaveClicks()

JOBS = [
    Job("heartbeat", HEARTBEAT_SECONDS, heartbeat),
    Job("outbox relay", config.OUTBOX_RELAY_SECONDS, relay),
    Job("save clicks", 0, save_clicks),  # back to back: each run waits up to 1 s for clicks
    Job("cleanup", 300, cleanup),  # every 5 minutes
    Job("weekly reports", config.REPORT_SCHEDULE_SECONDS, weekly_reports),
    Job("system health", config.HEALTH_SAMPLE_SECONDS, watch_queues),
]


async def keep_running(job: Job, stop: asyncio.Event) -> None:
    """Runs one job, waits, runs it again, until asked to stop."""
    while not stop.is_set():
        pause = job.every_seconds
        try:
            await job.run()
        except Exception:
            pause = max(job.every_seconds, FAILED_PAUSE_SECONDS)  # don't hammer a broker or database that's down
            log.exception("Job %r failed; trying again in %ss", job.name, pause)
        try:
            await asyncio.wait_for(stop.wait(), timeout=pause)  # wakes early on Ctrl+C
        except TimeoutError:
            pass


async def keep_consuming(name: str, consume: Callable[[asyncio.Event], Awaitable[None]], stop: asyncio.Event) -> None:
    """Runs a RabbitMQ consumer until asked to stop. If RabbitMQ is down (at start, or it goes away for good),
    it waits and starts the consumer again. Short broker restarts are handled inside (a robust connection)."""
    while not stop.is_set():
        try:
            await consume(stop)
        except Exception:
            log.exception("Consumer %r stopped; starting it again in %ss", name, FAILED_PAUSE_SECONDS)
            try:
                await asyncio.wait_for(stop.wait(), timeout=FAILED_PAUSE_SECONDS)
            except TimeoutError:
                pass


CONSUMERS = [
    ("emails", email_worker.consume),
    ("trash erase", delayed.consume_erase),
    ("delayed jobs", delayed.consume_later),
    ("notifications", notifications.consume),
    ("audit", audit.consume),
    ("reports", reports.consume),
]


async def main() -> None:
    setup_logging()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    await prepare()  # RabbitMQ topology + Kafka topics (never raises; a broker that's down is logged)
    log.info("Worker started with jobs: %s; consumers: %s", ", ".join(job.name for job in JOBS),
             ", ".join(name for name, _ in CONSUMERS))
    try:
        await asyncio.gather(*(keep_running(job, stop) for job in JOBS),
                             *(keep_consuming(name, consume, stop) for name, consume in CONSUMERS))
    finally:
        await save_clicks.close()
        await close_redis()
        await close_rabbit()
        log.info("Worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
