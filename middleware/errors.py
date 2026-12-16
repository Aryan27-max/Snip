"""Makes every error look the same, and logs it:

    {"status_code": 404, "error": "USER_NOT_FOUND", "message": "No account with this email."}

Two layers catch errors:

1. Inside each route: a try/except.
       try:
           ... the route's steps ...
       except AppError:
           raise                                   # our own error: already has the right status and message
       except Exception as exc:
           raise await unexpected(db, "registering the company", exc) from exc

   unexpected() logs what went wrong (with the traceback), undoes any half-saved database changes,
   and turns the error into a clear AppError, e.g. 503 DB_NOT_ACTIVE or 500 INTERNAL_ERROR
   "Something went wrong while registering the company."

2. Here, for the whole app: the handlers below turn any error that still reaches FastAPI
   (an AppError, bad input, an unknown URL, a bug outside a route) into the JSON above.
"""

import asyncio

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException

from middleware.logs import get_logger

log = get_logger("errors")


class AppError(Exception):
    """Raise this from any route, e.g.  raise AppError(404, "USER_NOT_FOUND", "No account with this email.")"""

    def __init__(self, status_code: int, error: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(f"{status_code} {error}: {message}")
        self.status_code = status_code
        self.error = error
        self.message = message
        self.headers = headers  # extra response headers, e.g. Retry-After on a 429


def error_json(status_code: int, error: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status_code": status_code, "error": error, "message": message},
        headers=headers,
    )


# Errors that mean "Postgres can't be reached": refused, timed out, or the connection dropped.
DB_DOWN_ERRORS = (OperationalError, InterfaceError, OSError, ConnectionError, asyncio.TimeoutError)


# ---------- Layer 1: called from each route's `except Exception` ----------


async def unexpected(db: AsyncSession | None, doing: str, exc: Exception) -> AppError:
    """Logs an error we didn't plan for and returns a clean AppError for the route to raise.

    doing: what the route was doing, in words: "registering the company", "sending the invite".
    """
    # 1. Undo anything not yet committed, so a half-finished change is never saved later.
    if db is not None:
        try:
            await db.rollback()
        except Exception:  # the connection itself may be broken; nothing more to undo then
            log.warning("Rollback failed while %s", doing, exc_info=True)

    # 2. Pick the answer by the kind of error.
    if isinstance(exc, IntegrityError):
        # A UNIQUE rule in Postgres said no. Usually two requests saved the same thing at the same moment
        # (our own checks run first, so this is the rare race between check and save).
        log.warning("Duplicate while %s: %s", doing, exc.orig)
        return AppError(409, "ALREADY_EXISTS", f"Something with these details was saved at the same moment while {doing}. Refresh and try again.")
    if isinstance(exc, DB_DOWN_ERRORS):
        log.error("Database unreachable while %s: %r", doing, exc)
        return AppError(503, "DB_NOT_ACTIVE", "The database is not reachable. Please try again later.")
    if isinstance(exc, SQLAlchemyError):
        log.exception("Database error while %s", doing, exc_info=exc)
        return AppError(500, "DB_ERROR", f"A database error happened while {doing}. Nothing was saved. Please try again.")

    log.exception("Unexpected error while %s", doing, exc_info=exc)
    return AppError(500, "INTERNAL_ERROR", f"Something went wrong while {doing}. Nothing was saved. Please try again.")


# ---------- Layer 2: the app-wide handlers ----------


def _where(request: Request) -> str:
    return f"{request.method} {request.url.path}"


def register_error_handlers(app: FastAPI) -> None:
    # 1. Errors we raise on purpose. 4xx = the caller's mistake (info), 5xx = our side (error).
    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError):
        if exc.status_code >= 500:
            log.error("%s %s on %s: %s", exc.status_code, exc.error, _where(request), exc.message)
        else:
            log.info("%s %s on %s: %s", exc.status_code, exc.error, _where(request), exc.message)
        return error_json(exc.status_code, exc.error, exc.message, exc.headers)

    # 2. The request body failed the Pydantic checks (missing field, weak password, bad email...).
    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError):
        try:
            first = exc.errors()[0]
            field = first["loc"][-1] if first.get("loc") else "body"
            message = str(first.get("msg", "is not valid")).removeprefix("Value error, ")
        except Exception:  # an unusual error shape: still answer clearly
            field, message = "body", "is not valid JSON or is missing fields"
        if exc.errors() and exc.errors()[0].get("type") == "json_invalid":  # e.g. a missing comma or quote
            field, message = "body", "isn't valid JSON (check commas, quotes and brackets)"
        elif field == "body" and message.lower().startswith(("json decode", "field required")):
            message = "send a JSON body with the fields this route needs"
        is_weak_password = (field, request.url.path) in {
            ("password", "/auth/activate"),
            ("new_password", "/auth/reset-password"),
        }
        error = "WEAK_PASSWORD" if is_weak_password else "VALIDATION_ERROR"
        log.info("400 %s on %s: %s: %s", error, _where(request), field, message)  # never the values themselves
        return error_json(400, error, f"{field}: {message}")

    # 3. Unknown URL or wrong method.
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        error = {404: "ROUTE_NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        log.info("%s %s on %s", exc.status_code, error, _where(request))
        return error_json(exc.status_code, error, str(exc.detail))

    # 4. Postgres is down (raised outside a route's try, e.g. while opening the session).
    async def db_down(request: Request, exc: Exception):
        log.error("Database unreachable on %s: %r", _where(request), exc)
        return error_json(503, "DB_NOT_ACTIVE", "The database is not reachable. Please try again later.")

    for db_error in DB_DOWN_ERRORS:
        app.add_exception_handler(db_error, db_down)

    # 5. A duplicate that slipped past a route's try (shouldn't happen, but answer cleanly).
    @app.exception_handler(IntegrityError)
    async def duplicate(request: Request, exc: IntegrityError):
        log.warning("Duplicate on %s: %s", _where(request), exc.orig)
        return error_json(409, "ALREADY_EXISTS", "Something with these details already exists. Refresh and try again.")

    # 6. Anything else is a bug. The full traceback goes to the log, never to the caller.
    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        log.exception("Unhandled error on %s", _where(request), exc_info=exc)
        return error_json(500, "INTERNAL_ERROR", "Something went wrong on our side.")
