"""Starts the app.   Run:  uvicorn main:app --reload    Docs: http://127.0.0.1:8000/docs"""

import time

from fastapi import Depends, FastAPI, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from middleware.errors import AppError, error_json, register_error_handlers, unexpected
from middleware.logs import get_logger, setup_logging
from routes import auth, cloud, companies, google_auth, invites, oauth, oauth_token, oidc, password, rbac, users

setup_logging()
log = get_logger("main")

app = FastAPI(title="Snip")

register_error_handlers(app)

app.include_router(companies.router)
app.include_router(invites.router)
app.include_router(users.router)
app.include_router(auth.router)
app.include_router(google_auth.router)
app.include_router(password.router)
app.include_router(rbac.router)
app.include_router(oidc.router)
app.include_router(cloud.router)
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
    return response


@app.get("/health")
async def health(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))  # the smallest possible question to Postgres
    except Exception as exc:
        raise await unexpected(None, "checking the database", exc) from exc  # Postgres down → 503 DB_NOT_ACTIVE
    return {"status": "ok", "database": "active"}
