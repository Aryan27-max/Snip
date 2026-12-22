"""Routes: Login with Snip, handshake 1 (the authorize page's backend).

The authorize page is the frontend page /oauth/authorize (see the discovery document). It uses:

    GET  /oauth/authorize/check   the link's values (+ the snip_session cookie) → which app, who's signed in,
                                  are they on the allowlist, have they said "Allow" before
    POST /auth/login, /auth/code… the normal Snip sign-in (routes/auth/auth.py): it sets the same session cookie
    POST /auth/logout             "Use another account"
    POST /oauth/authorize         the link's values + approve → where to send the browser:
                                  approve=true  → redirect_uri?code=…&state=…          (the one-time code)
                                  approve=false → redirect_uri?error=access_denied&state=…

One session for everything: signed in on Snip means signed in here, and the other way round.
Other sites can't approve an app for you: their POSTs don't carry the cookie (SameSite=Lax), and
"Allow" also needs the X-CSRF-Token header (services/auth/sessions.py). The code goes only to an
address listed on the project.
"""

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import OAuthConsent
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from services.auth.oauth_authorize import (
    AuthorizeParams,
    check_request,
    has_consented,
    issue_code,
    member_role,
    owner_company_name,
    with_query,
)
from services.auth.sessions import COOKIE_NAME, clear_cookies, csrf_ok, find_session

router = APIRouter(prefix="/oauth", tags=["login with snip"])
log = get_logger("routes.auth.oauth")

SessionCookie = Annotated[str | None, Cookie(alias=COOKIE_NAME)]


def person(user) -> dict:
    return {"full_name": user.full_name, "email": user.email}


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
        company = await owner_company_name(db, project)  # read now: signing in below switches to the person's company
        row = await find_session(db, snip_session)
        user = row.user if row else None
        if snip_session and user is None:
            clear_cookies(response)  # ended or no good: forget it
        role = await member_role(db, project, user) if user else None
        return {
            "project": {"name": project.name, "company": company},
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


# ---------- 2. Allow or deny → where the browser goes next ----------


class DecisionIn(AuthorizeParams):
    approve: bool


@router.post("/authorize")
async def authorize(body: DecisionIn, request: Request, snip_session: SessionCookie = None, db: AsyncSession = Depends(get_db)):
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

        row = await find_session(db, snip_session)
        if row is None:
            raise AppError(401, "SESSION_ENDED", "Your Snip session ended. Sign in again.")
        if not csrf_ok(request, snip_session):
            raise AppError(403, "CSRF_FAILED", "This request didn't come from a Snip page. Reload the page and try again.")
        user = row.user
        role = await member_role(db, project, user)
        if role is None:
            raise AppError(403, "NOT_ALLOWED", f"You're not on {project.name}'s list in Snip Cloud. Ask its owner to add you.")

        if not await has_consented(db, project, user):
            db.add(OAuthConsent(oauth_client_id=project.id, user_id=user.id))  # remember "Allow"
        code = await issue_code(db, project, user, body, scopes)
        await db.commit()
        log.info("User %s allowed project %s; code issued", user.id, project.client_id)
        return {"redirect": with_query(body.redirect_uri, {"code": code, "state": body.state})}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "finishing the sign-in", exc) from exc
