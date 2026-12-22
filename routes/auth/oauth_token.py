"""Route: Login with Snip, handshake 2. The app's server swaps the one-time code for an ID token.

    POST /oauth/token        (application/x-www-form-urlencoded, as OAuth requires)
        grant_type=authorization_code
        code=…               the one-time code from handshake 1
        redirect_uri=…       the same address as in the authorize link
        client_id=snip_…
        client_secret=…      only the app's server knows it: this call must never come from a browser
        code_verifier=…      the PKCE secret the app made before handshake 1

    200 {"id_token": "eyJ…", "expires_in": 600, "scope": "openid email profile"}
        Only an ID token: Snip has no APIs for apps to call yet, so there's no access token to hand out.
    4xx {"error": "invalid_request" | "invalid_client" | "invalid_grant" | "unsupported_grant_type",
         "error_description": "…"}

Errors use OAuth's own shape (RFC 6749 section 5.2), not Snip's usual {status_code, error, message},
because OAuth libraries read "error". Every answer says Cache-Control: no-store.
The checks are in services/auth/oauth_token.py.
"""

from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from services.auth.oauth_token import OAuthError, check_client, make_id_token, use_code

router = APIRouter(prefix="/oauth", tags=["login with snip"])
log = get_logger("routes.auth.oauth_token")

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}  # tokens must never be cached
REQUIRED = ("grant_type", "code", "redirect_uri", "client_id", "client_secret", "code_verifier")


def oauth_error(err: OAuthError) -> JSONResponse:
    headers = dict(NO_STORE)
    if err.status_code == 401:
        headers["WWW-Authenticate"] = 'Basic realm="snip"'  # RFC 6749 asks for this with invalid_client
    return JSONResponse({"error": err.error, "error_description": err.description}, status_code=err.status_code, headers=headers)


async def read_form(request: Request) -> dict[str, str]:
    """The body as a dict. A value sent twice is refused (RFC 6749: parameters must not repeat)."""
    if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        raise OAuthError(400, "invalid_request", "Send the body as application/x-www-form-urlencoded.")
    try:
        fields = parse_qs((await request.body()).decode(), keep_blank_values=True, max_num_fields=20)
    except (UnicodeDecodeError, ValueError) as exc:
        raise OAuthError(400, "invalid_request", "The body couldn't be read.") from exc
    repeated = [name for name, values in fields.items() if len(values) > 1]
    if repeated:
        raise OAuthError(400, "invalid_request", f"'{repeated[0]}' was sent more than once.")
    return {name: values[0] for name, values in fields.items()}


@router.post("/token")
async def token(request: Request, db: AsyncSession = Depends(get_db)):
    try:
        form = await read_form(request)
        missing = [name for name in REQUIRED if not form.get(name)]
        if missing:
            raise OAuthError(400, "invalid_request", f"Missing {', '.join(missing)}.")
        if form["grant_type"] != "authorization_code":
            raise OAuthError(400, "unsupported_grant_type", "Snip only supports grant_type=authorization_code.")

        project = await check_client(db, form["client_id"], form["client_secret"])
        try:
            row, user = await use_code(db, project, form["code"], form["redirect_uri"], form["code_verifier"])
        except OAuthError:
            await db.commit()  # keep the deletion: a code someone tried to misuse is gone for good
            raise
        id_token = await make_id_token(db, project, user, row)
        await db.commit()
        log.info("Project %s got an ID token for user %s", project.client_id, user.id)
        return JSONResponse(
            {"id_token": id_token, "expires_in": config.OAUTH_ID_TOKEN_MINUTES * 60, "scope": row.scope},
            headers=NO_STORE,
        )
    except OAuthError as err:
        log.info("Token request refused: %s (%s)", err.error, err.description)
        return oauth_error(err)
    except AppError:
        raise  # e.g. 500 SIGNING_KEY_UNAVAILABLE
    except Exception as exc:
        raise await unexpected(db, "making the ID token", exc) from exc
