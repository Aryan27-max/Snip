"""The background worker: jobs that must never slow a request down.

Run it next to the API:   .venv/bin/python -m worker        (Ctrl+C stops it cleanly)

Each job runs again every few seconds, forever. A job that fails is logged and simply tried again next
time; one broken job never stops the others.

Jobs:
  heartbeat     tells /health the worker is alive
  save clicks   moves clicks from the Redis queue into Postgres, in batches (services/clicks.py). With
                REDIRECT_MODE=redis the redirect only queues them; without this job they wait in Redis
                (/health shows how many). In postgres mode it finds the queue empty.
  cleanup       deletes ended sessions, expired codes, old rate-limit windows, and links in Trash
                for 30+ days (services/cleanup.py)
"""

import asyncio
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from database.redis import HEARTBEAT_KEY, HEARTBEAT_SECONDS, close_redis, redis
from middleware.logs import get_logger, setup_logging
from services.cleanup import remove_expired
from services.clicks import save_queued

log = get_logger("worker")


@dataclass(frozen=True)
class Job:
    name: str
    every_seconds: float
    run: Callable[[], Awaitable[None]]


async def heartbeat() -> None:
    """Writes the time to Redis with a short expiry. If the worker stops, the key vanishes on its own."""
    await redis().set(HEARTBEAT_KEY, int(time.time()), ex=HEARTBEAT_SECONDS * 3)


async def cleanup() -> None:
    counts = await remove_expired()
    if any(counts.values()):
        log.info("Cleaned up: %s", ", ".join(f"{count} {name}" for name, count in counts.items() if count))


async def save_clicks() -> None:
    saved = await save_queued()
    if saved:
        log.info("Saved %d click(s) from the queue", saved)


JOBS = [
    Job("heartbeat", HEARTBEAT_SECONDS, heartbeat),
    Job("save clicks", 1, save_clicks),  # empties the queue, then looks again a second later
    Job("cleanup", 300, cleanup),  # every 5 minutes
]


async def keep_running(job: Job, stop: asyncio.Event) -> None:
    """Runs one job, waits, runs it again, until asked to stop."""
    while not stop.is_set():
        try:
            await job.run()
        except Exception:
            log.exception("Job %r failed; trying again in %ss", job.name, job.every_seconds)
        try:
            await asyncio.wait_for(stop.wait(), timeout=job.every_seconds)  # wakes early on Ctrl+C
        except TimeoutError:
            pass


async def main() -> None:
    setup_logging()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    log.info("Worker started with jobs: %s", ", ".join(job.name for job in JOBS))
    try:
        await asyncio.gather(*(keep_running(job, stop) for job in JOBS))
    finally:
        await close_redis()
        log.info("Worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
