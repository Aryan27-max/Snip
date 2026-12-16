"""Starts the app.   Run:  uvicorn main:app --reload    Docs: http://127.0.0.1:8000/docs"""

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
from routes import (auth, cloud, companies, google_auth, invites, link_qr, link_sharing, link_stats, links, oauth, oauth_token, oidc, password,
                    rbac, redirects, signup, users, workspaces)
from services import clicks, rate_limit

setup_logging()
log = get_logger("main")



@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield  # the app runs here
    await close_redis()  # on shutdown: close Redis connections cleanly


app = FastAPI(title="Snip", lifespan=lifespan)

register_error_handlers(app)

app.include_router(signup.router)
app.include_router(companies.router)
app.include_router(invites.router)
app.include_router(users.router)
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
    """One log line per request:  POST /auth/login → 401 (12 ms).  Query strings are left out (tokens live there)."""
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:  # the error handlers normally answer first; this is the last safety net
        log.exception("%s %s crashed", request.method, request.url.path, exc_info=exc)
        response = error_json(500, "INTERNAL_ERROR", "Something went wrong on our side.")
    took = (time.perf_counter() - started) * 1000
    log.info("%s %s → %s (%.0f ms)", request.method, request.url.path, response.status_code, took)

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
    rls = f"OFF: {who.name} bypasses it (see database/app_role.py)" if who.bypasses else f"on (as {who.name})"
    if who.bypasses:
        log.warning("Connected to Postgres as %s, which bypasses row-level security", who.name)
    return {"status": "ok", "database": "active", "redis": "active", "worker": worker,
            "rate_limits": config.RATE_LIMIT_BACKEND, "row_level_security": rls,
            # The public redirect (Phase 9): how it runs, clicks waiting for the worker, and clicks this API
            # process couldn't save since it started (PRD FR-R6: "record how often this happens under load").
            "redirects": config.REDIRECT_MODE, "click_queue": await clicks.waiting(), "clicks_lost": clicks.COUNTS["lost"],
            # Limit checks the counter store couldn't answer in time, since this API process started: let
            # through unchecked (redirects, signed-in requests) or refused with 503 (sign-in). Should be 0;
            # under overload the load test saw most redirects skip their limit (loadtest/report.html).
            "limit_checks_skipped": rate_limit.COUNTS["skipped"], "limit_checks_refused": rate_limit.COUNTS["refused"]}


# LAST, on purpose: the public redirect's /{code} matches any single path segment, so every route above
# (and FastAPI's /docs, /redoc, /openapi.json) has to be registered before it.
app.include_router(redirects.router)
