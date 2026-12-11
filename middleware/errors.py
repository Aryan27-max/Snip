"""Makes every error look the same:

    {"status_code": 404, "error": "USER_NOT_FOUND", "message": "No account with this email."}

These handlers are the app's big try/except: when a route raises an error,
FastAPI catches it here and turns it into the JSON above.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from starlette.exceptions import HTTPException


class AppError(Exception):
    """Raise this from any route, e.g.  raise AppError(404, "USER_NOT_FOUND", "No account with this email.")"""

    def __init__(self, status_code: int, error: str, message: str):
        self.status_code = status_code
        self.error = error
        self.message = message


def error_json(status_code: int, error: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status_code": status_code, "error": error, "message": message},
    )


def register_error_handlers(app: FastAPI) -> None:
    # 1. Errors we raise on purpose.
    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError):
        return error_json(exc.status_code, exc.error, exc.message)

    # 2. The request body failed the Pydantic checks (missing field, weak password, bad email...).
    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError):
        first = exc.errors()[0]
        field = first["loc"][-1]
        message = first["msg"].removeprefix("Value error, ")
        is_weak_password = (field, request.url.path) in {
            ("password", "/auth/register"),
            ("new_password", "/auth/reset-password"),
        }
        return error_json(400, "WEAK_PASSWORD" if is_weak_password else "VALIDATION_ERROR", f"{field}: {message}")

    # 3. Unknown URL or wrong method.
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        error = "ROUTE_NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
        return error_json(exc.status_code, error, str(exc.detail))

    # 4. Postgres is down: connection refused, timed out, or dropped.
    async def db_down(request: Request, exc: Exception):
        return error_json(503, "DB_NOT_ACTIVE", "The database is not reachable. Please try again later.")

    for db_error in (OSError, OperationalError, InterfaceError):
        app.add_exception_handler(db_error, db_down)

    # 5. Anything else is a bug. The full error still prints in the terminal.
    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        return error_json(500, "INTERNAL_ERROR", "Something went wrong on our side.")
