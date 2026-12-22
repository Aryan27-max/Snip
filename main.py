"""Starts the app.   Run:  uvicorn main:app --reload    Docs: http://127.0.0.1:8000/docs"""

import asyncio
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.redis import HEARTBEAT_KEY, close_redis, redis, redis_ok
from middleware.errors import AppError, error_json, register_error_handlers, unexpected
from middleware.logs import get_logger, setup_logging
from routes.admin import audit, reports, system_health
from routes.auth import auth, google_auth, oauth, oauth_token, oidc, password, signup
from routes.links import link_qr, link_sharing, link_stats, links, redirects
from routes.notify import emails, notifications
from routes.org import cloud, companies, invites, rbac, users, workspaces
from services import rate_limit
from services.links import clicks
from services.messaging import brokers, outbox
from services.messaging.kafka import close_kafka
from services.messaging.kafka import producer as kafka_producer
from services.messaging.rabbit import close_rabbit

setup_logging()
log = get_logger("main")



@asynccontextmanager
async def lifespan(_app: FastAPI):
    # On start: declare RabbitMQ's exchanges and queues and create Kafka's topics (Phase 15, FR-MQ1).
    # A broker that's down doesn't stop the API; /health shows it.
    await brokers.prepare()
    # Clicks (Phase 16): connect the Kafka producer now, so the first visitor doesn't wait for it, and resend
    # buffered clicks every second (the buffer fills only while Kafka is down or slow).
    await kafka_producer()
    stop = asyncio.Event()
    flusher = asyncio.create_task(clicks.keep_flushing(stop))
    yield  # the app runs here
    stop.set()
    await flusher
    await clicks.flush_buffer()  # one last try for anything buffered
    await close_kafka()  # sends what the producer still holds
    await close_redis()  # on shutdown: close Redis and RabbitMQ connections cleanly
    await close_rabbit()


app = FastAPI(title="Snip", lifespan=lifespan)

register_error_handlers(app)

app.include_router(signup.router)
app.include_router(companies.router)
app.include_router(invites.router)
app.include_router(users.router)
app.include_router(emails.router)
app.include_router(audit.router)
app.include_router(notifications.router)
app.include_router(reports.router)
app.include_router(system_health.router)
app.include_router(auth.router)
app.include_router(google_auth.router)
app.include_router(password.router)
app.include_router(rbac.router)
app.include_router(oidc.router)
app.include_router(cloud.router)
app.include_router(workspaces.router)
# Before links: /links/shared, /links/alerts and /links/export.csv must match before /links/{link_id}.
app.include_router(link_qr.router)
app.include_router(link_sharing.router)
app.include_router(link_stats.router)
app.include_router(links.router)
app.include_router(oauth.router)
app.include_router(oauth_token.router)
log.info("Snip API loaded")


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """One log line per request:  POST /auth/login → 401 (12 ms).  Query strings are left out (tokens live there).
    Also: no browser keeps an answer unless its route said so (below), and the rate-limit headers."""
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:  # the error handlers normally answer first; this is the last safety net
        log.exception("%s %s crashed", request.method, request.url.path, exc_info=exc)
        response = error_json(500, "INTERNAL_ERROR", "Something went wrong on our side.")
    took = (time.perf_counter() - started) * 1000
    log.info("%s %s → %s (%.0f ms)", request.method, request.url.path, response.status_code, took)

    # Answers are about the person asking, so a browser may not keep them, unless the route chose otherwise (the
    # redirect's 90 s, OIDC discovery's day). Without this, Chrome keeps any 410 forever: in the Phase 21 drill
    # one person's "report expired" was replayed to the next person signed in on the same browser.
    response.headers.setdefault("Cache-Control", "no-store")

    # A rate limit was checked (services/rate_limit.py): say how much is left (PRD FR-RL3).
    decision = getattr(request.state, "rate_limit", None)
    if decision is not None and decision.checked:
        response.headers["RateLimit-Limit"] = str(decision.rule.limit)
        response.headers["RateLimit-Remaining"] = str(decision.remaining)
    return response


@app.get("/health")
async def health(db: AsyncSession = Depends(get_db)):
    try:
        # Who we're connected as. A superuser (or a BYPASSRLS role) skips row-level security: say so loudly.
        who = (await db.execute(text(
            "SELECT current_user AS name, rolsuper OR rolbypassrls AS bypasses FROM pg_roles WHERE rolname = current_user"
        ))).one()
    except Exception as exc:
        raise await unexpected(None, "checking the database", exc) from exc  # Postgres down → 503 DB_NOT_ACTIVE

    if not await redis_ok():
        raise AppError(503, "REDIS_NOT_ACTIVE", "Redis is not reachable. Please try again later.")

    # The worker (python -m worker) refreshes this key every few seconds. Not running isn't an error for the
    # API itself, so it's reported, not failed: clicks would wait in the queue until the worker comes back.
    worker = "running" if await redis().exists(HEARTBEAT_KEY) else "not running"
    # The message brokers (Phase 15): reported, not failed, like the worker. The redirect keeps working
    # without them (clicks are buffered, FR-MQ4); background work waits until they're back.
    broker_status = await brokers.status()
    rls = f"OFF: {who.name} bypasses it (see database/app_role.py)" if who.bypasses else f"on (as {who.name})"
    if who.bypasses:
        log.warning("Connected to Postgres as %s, which bypasses row-level security", who.name)
    return {"status": "ok", "database": "active", "redis": "active", "worker": worker, **broker_status,
            "rate_limits": config.RATE_LIMIT_BACKEND, "row_level_security": rls,
            # The public redirect: how it runs; clicks on Kafka the worker hasn't saved yet (null if Kafka can't be
            # asked); clicks this API process is holding while Kafka is down (FR-MQ4); and clicks it couldn't save
            # at all since it started (PRD FR-R6: "record how often this happens under load").
            "redirects": config.REDIRECT_MODE, "click_queue": await clicks.waiting(), "click_buffer": len(clicks.BUFFER),
            "clicks_lost": clicks.COUNTS["lost"],
            # Events saved with their change but not sent to RabbitMQ yet (Phase 20): the worker's relay sends
            # them within a second; a number that keeps growing means RabbitMQ or the worker is down.
            "outbox_waiting": await outbox.waiting(),
            # Limit checks the counter store couldn't answer in time, since this API process started: let
            # through unchecked (redirects, signed-in requests) or refused with 503 (sign-in). Should be 0;
            # under overload the load test saw most redirects skip their limit (loadtest/report.html).
            "limit_checks_skipped": rate_limit.COUNTS["skipped"], "limit_checks_refused": rate_limit.COUNTS["refused"]}


# LAST, on purpose: the public redirect's /{code} matches any single path segment, so every route above
# (and FastAPI's /docs, /redoc, /openapi.json) has to be registered before it.
app.include_router(redirects.router)
