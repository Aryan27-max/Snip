"""Routes: Sign in with Google (OpenID Connect).

    GET  /auth/google/start      → {"authorization_url": ...}, and sets the snip_google_login cookie
    POST /auth/google/callback   {"code", "state"} → signed in (the session cookie), like POST /auth/login;
                                 admins get an emailed code first, then POST /auth/login/verify {…, step: "google"}

How the browser uses them (frontend: LoginFlow.tsx and app/login/google/page.tsx):
    1. "Continue with Google" calls /start, then goes to authorization_url
    2. the person picks a Google account; Google sends the browser to /login/google?code=...&state=...
    3. that page posts code + state to /callback (the browser adds the cookie by itself)
    4. it's signed in (the session cookie), or, for an admin, asks for the emailed code

Who can sign in with Google? Someone with an ACTIVE Snip account whose PERSONAL email is that Google
account (Gmail or Google Workspace). People still join by invite: Google never creates accounts.
Google replaces the password. Admins still need an emailed code after it (PRD: admins always use two steps).

The protocol details are in services/auth/google_oidc.py, google_id_token.py and google_login_cookie.py.
"""

import secrets

from fastapi import APIRouter, Cookie, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import User
from database.tenant import person_by
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from middleware.permissions import ADMIN
from routes.validators import mask_email
from services.notify.mailer import send_otp_email
from services.auth.otp import create_otp
from services.auth.sessions import session_info, start_session
from services.auth.google_id_token import verify_id_token
from services.auth.google_login_cookie import COOKIE_NAME, clear_login_cookie, read_login_cookie, set_login_cookie
from services.auth.google_oidc import authorization_url, ensure_configured, exchange_code, new_login
from services.org.users import user_info

router = APIRouter(prefix="/auth/google", tags=["google sign-in"])
log = get_logger("routes.auth.google_auth")


# ---------- Start: make the Google link ----------


@router.get("/start")
async def start_google_login(response: Response):
    try:
        ensure_configured()

        login = new_login()  # 1. fresh state, nonce and PKCE verifier for this one sign-in
        url = await authorization_url(login)  # 2. Google's sign-in link (carries state, nonce and the verifier's HASH)
        set_login_cookie(response, login)  # 3. remember all three in this browser for 10 minutes

        return {
            "authorization_url": url,
            "redirect_uri": config.GOOGLE_REDIRECT_URI,  # shown to help with "redirect_uri_mismatch" errors
            "expires_in_minutes": config.GOOGLE_LOGIN_MINUTES,
            "next_step": "Open authorization_url in a browser. Google sends you back to redirect_uri with ?code=...&state=...",
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(None, "starting the Google sign-in", exc) from exc


# ---------- Callback: the browser is back from Google with a code ----------


class CallbackIn(BaseModel):
    code: str = Field(min_length=1, max_length=2048)  # one-time code from Google, e.g. "4/0AVG7fiQ..."
    state: str = Field(min_length=1, max_length=512)  # the state from the redirect, unchanged


@router.post("/callback")
async def finish_google_login(
    body: CallbackIn,
    request: Request,
    response: Response,
    login_cookie: str | None = Cookie(default=None, alias=COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
):
    try:
        ensure_configured()

        # 1. The cookie from /start says what we expect back. Missing or expired → start again.
        expected = read_login_cookie(login_cookie)

        # 2. state must match: this browser is the one that started this sign-in (stops login CSRF).
        if not secrets.compare_digest(body.state, expected.state):
            raise AppError(
                400, "GOOGLE_STATE_MISMATCH",
                "This Google sign-in wasn't started in this browser (state doesn't match). Start again.",
            )

        # 3. Swap the code for tokens, server to server. Google checks our client secret and the PKCE verifier.
        tokens = await exchange_code(body.code, expected.verifier)

        # 4. Check the ID token (signature, aud, exp, iss, nonce, email_verified) and read who this is.
        claims = await verify_id_token(tokens["id_token"], expected.nonce)

        # 5. Find their Snip account (and remember their Google id the first time).
        user = await find_google_user(db, claims)

        # 6. This sign-in is used up: delete the cookie. Google's own tokens are simply dropped here.
        clear_login_cookie(response)

        if user.role.name == ADMIN:  # admins: Google was step one, an emailed code is step two
            code = await create_otp(db, user, "google_step")
            await send_otp_email(user, code, purpose="google_step")
            await db.commit()
            log.info("User %s passed Google; code sent", user.id)
            return {
                "message": f"Google says it's you. We emailed a 6-digit code to {mask_email(user.email)}.",
                "otp_required": True,
                "email": user.email,
                "step": "google",
                "otp_expires_in_minutes": config.OTP_MINUTES,
            }

        row = await start_session(db, response, request, user, "google")  # commits (also the google_sub link)
        return {
            "message": f"Hi, {user.full_name} from {user.company.name}",
            "signed_in": True,
            "user": user_info(user),
            "session": session_info(row),
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "finishing the Google sign-in", exc) from exc


# ---------- Which Snip user is this Google account? ----------
#   first time  → the verified Google email must be a user's work email; then save Google's "sub"
#   after that  → match on users.google_sub: Google's permanent id, which survives an email change
# Linking only happens with email_verified = true (checked in step 4). The work email was also
# proven by the invite link or sign-up code, so a Google account can only be linked to the inbox it really owns.


async def find_google_user(db: AsyncSession, claims: dict) -> User:
    google_id = str(claims.get("sub") or "")
    email = str(claims.get("email") or "").strip().lower()
    if not google_id or not email:  # verify_id_token already requires both; this is a second guard
        raise AppError(401, "GOOGLE_TOKEN_INVALID", "Google's ID token is missing who you are (sub or email).")

    # Each lookup also makes the request act as that person (row-level security: database/tenant.py).
    user = await person_by(db, "google", google_id)  # signed in with Google before?
    if user is None:
        user = await person_by(db, "email", email)  # first time: match the email
        if user is None:
            raise AppError(
                404, "GOOGLE_ACCOUNT_NOT_FOUND",
                f"No Snip account uses {email}. Sign in with Google using your work email's Google account.",
            )
        if user.google_sub is not None:
            # This Snip account is already linked to a DIFFERENT Google account. Never switch silently.
            raise AppError(409, "GOOGLE_ACCOUNT_MISMATCH", "This Snip account is linked to a different Google account.")

    if user.disabled_at is not None:  # Google proved who they are, so we can say why (PRD FR-A5)
        raise AppError(403, "ACCOUNT_DISABLED", "Your account has been disabled. Ask your company admin.")
    if not user.is_active:
        raise AppError(
            403, "ACCOUNT_NOT_ACTIVE", "This account isn't activated yet. Open the invite link in your email first."
        )

    if user.google_sub is None:
        user.google_sub = google_id  # saved by the commit in the route
        log.info("Linked user %s to their Google account", user.id)
    return user
