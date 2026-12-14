"""Routes: Login with Snip, handshake 1 (the authorize page's backend).

The authorize page is the frontend page /oauth/authorize (see the discovery document). It uses:

    GET  /oauth/authorize/check   the link's values (+ the snip_session cookie) → which app, who's signed in,
                                  are they on the allowlist, have they said "Allow" before
    POST /auth/login              (existing) company email + password → a code is emailed
    POST /auth/login/resend       (existing) a new code
    POST /oauth/session           company email + code → sets the snip_session cookie (no Bearer token)
    POST /oauth/logout            clears the cookie ("Use another account")
    POST /oauth/authorize         the link's values + approve → where to send the browser:
                                  approve=true  → redirect_uri?code=…&state=…          (the one-time code)
                                  approve=false → redirect_uri?error=access_denied&state=…

What the cookie can't be used for: other sites can't send it with a POST (SameSite=Lax), so they
can't approve an app for you. The code goes only to an address listed on the project.
"""

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import OAuthConsent
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.auth import VerifyIn, find_login_user
from services.oauth_authorize import (
    AuthorizeParams,
    check_request,
    has_consented,
    issue_code,
    member_role,
    owner_company_name,
    with_query,
)
from services.otp import verify_otp
from services.snip_session import COOKIE_NAME, clear_session_cookie, session_user, set_session_cookie

router = APIRouter(prefix="/oauth", tags=["login with snip"])
log = get_logger("routes.oauth")

SessionCookie = Annotated[str | None, Cookie(alias=COOKIE_NAME)]


def person(user) -> dict:
    return {"full_name": user.full_name, "email": user.company_email}


# ---------- 1. The page asks: what is this request, and who is here? ----------


@router.get("/authorize/check")
async def authorize_check(
    response: Response,
    params: Annotated[AuthorizeParams, Query()],
    snip_session: SessionCookie = None,
    db: AsyncSession = Depends(get_db),
):
    try:
        project, scopes = await check_request(db, params)
        user = await session_user(db, snip_session)
        if snip_session and user is None:
            clear_session_cookie(response)  # expired or no good: forget it
        role = await member_role(db, project, user) if user else None
        return {
            "project": {"name": project.name, "company": await owner_company_name(db, project)},
            "scopes": scopes,
            "user": person(user) if user else None,  # null → show the sign-in form
            "allowed": role is not None if user else None,  # false → "you don't have access"
            "role": role,
            "consented": await has_consented(db, project, user) if role else False,  # true → skip the consent screen
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "checking the sign-in request", exc) from exc


# ---------- 2. Sign in to Snip: the code step sets the session cookie ----------


@router.post("/session")
async def start_session(body: VerifyIn, response: Response, db: AsyncSession = Depends(get_db)):
    try:
        user = await find_login_user(db, body.email)
        await verify_otp(db, user, body.otp)  # raises unless the code is right
        await db.commit()  # the used code is deleted
        set_session_cookie(response, user)
        log.info("%s signed in to Snip for Login with Snip", user.username)
        return {"message": f"Signed in to Snip as {user.full_name}.", "user": person(user)}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "checking your login code", exc) from exc


@router.post("/logout")
async def end_session(response: Response):
    clear_session_cookie(response)
    return {"message": "Signed out of Snip in this browser."}


# ---------- 3. Allow or deny → where the browser goes next ----------


class DecisionIn(AuthorizeParams):
    approve: bool


@router.post("/authorize")
async def authorize(body: DecisionIn, snip_session: SessionCookie = None, db: AsyncSession = Depends(get_db)):
    try:
        project, scopes = await check_request(db, body)  # from here on, redirect_uri is safe to use

        if not body.approve:  # "Deny", "Cancel" or "Back to the app": works signed in or not
            log.info("Sign-in to project %s was cancelled", project.client_id)
            return {
                "redirect": with_query(
                    body.redirect_uri,
                    {"error": "access_denied", "error_description": "The person didn't allow it.", "state": body.state},
                )
            }

        user = await session_user(db, snip_session)
        if user is None:
            raise AppError(401, "SESSION_MISSING", "Your Snip session ended. Sign in again.")
        role = await member_role(db, project, user)
        if role is None:
            raise AppError(403, "NOT_ALLOWED", f"You're not on {project.name}'s list in Snip Cloud. Ask its owner to add you.")

        if not await has_consented(db, project, user):
            db.add(OAuthConsent(oauth_client_id=project.id, user_id=user.id))  # remember "Allow"
        code = await issue_code(db, project, user, body, scopes)
        await db.commit()
        log.info("%s allowed project %s; code issued", user.username, project.client_id)
        return {"redirect": with_query(body.redirect_uri, {"code": code, "state": body.state})}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "finishing the sign-in", exc) from exc
