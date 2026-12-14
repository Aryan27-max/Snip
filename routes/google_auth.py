"""Routes: Sign in with Google (OpenID Connect).

    GET  /auth/google/start      → {"authorization_url": ...}, and sets the snip_google_login cookie
    POST /auth/google/callback   {"code", "state"} → the same answer as POST /auth/login/verify (Snip's JWT)

How the browser uses them (frontend: LoginFlow.tsx and app/login/google/page.tsx):
    1. "Continue with Google" calls /start, then goes to authorization_url
    2. the person picks a Google account; Google sends the browser to /login/google?code=...&state=...
    3. that page posts code + state to /callback (the browser adds the cookie by itself)
    4. it saves the JWT like a normal sign-in

Who can sign in with Google? Someone with an ACTIVE Snip account whose PERSONAL email is that Google
account (Gmail or Google Workspace). People still join by invite: Google never creates accounts.
Google replaces both the password and the emailed code, because Google has already checked who they are.

The protocol details are in services/google_oidc.py, google_id_token.py and google_login_cookie.py.
"""

import secrets

from fastapi import APIRouter, Cookie, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import User
from middleware.auth import create_token
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from services.google_id_token import verify_id_token
from services.google_login_cookie import COOKIE_NAME, clear_login_cookie, read_login_cookie, set_login_cookie
from services.google_oidc import authorization_url, ensure_configured, exchange_code, new_login
from services.users import user_info

router = APIRouter(prefix="/auth/google", tags=["google sign-in"])
log = get_logger("routes.google_auth")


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
        await db.commit()
        log.info("%s signed in with Google", user.username)

        # 6. This sign-in is used up: delete the cookie. Then answer exactly like the OTP sign-in does.
        #    Google's own tokens are simply dropped here; Snip doesn't keep them.
        clear_login_cookie(response)
        return {
            "message": f"Hi, {user.full_name} from {user.company.name}",
            "access_token": create_token(user),
            "token_type": "bearer",
            "expires_in_minutes": config.TOKEN_MINUTES,
            "user": user_info(user),
            "signed_in_with": "google",
        }
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(db, "finishing the Google sign-in", exc) from exc


# ---------- Which Snip user is this Google account? ----------
#   first time  → the verified Google email must be a user's PERSONAL email; then save Google's "sub"
#   after that  → match on users.google_sub: Google's permanent id, which survives an email change
# Linking only happens with email_verified = true (checked in step 4). The personal email was also
# proven by the invite link, so a Google account can only be linked to the inbox it really owns.


async def find_google_user(db: AsyncSession, claims: dict) -> User:
    google_id = str(claims.get("sub") or "")
    email = str(claims.get("email") or "").strip().lower()
    if not google_id or not email:  # verify_id_token already requires both; this is a second guard
        raise AppError(401, "GOOGLE_TOKEN_INVALID", "Google's ID token is missing who you are (sub or email).")

    user = await db.scalar(select(User).where(User.google_sub == google_id))  # signed in with Google before?
    if user is None:
        user = await db.scalar(select(User).where(User.personal_email == email))  # first time: match the email
        if user is None:
            raise AppError(
                404, "GOOGLE_ACCOUNT_NOT_FOUND",
                f"No Snip account uses {email}. Google sign-in works with the personal email your invite was sent to.",
            )
        if user.google_sub is not None:
            # This Snip account is already linked to a DIFFERENT Google account. Never switch silently.
            raise AppError(409, "GOOGLE_ACCOUNT_MISMATCH", "This Snip account is linked to a different Google account.")

    if not user.is_active:
        raise AppError(
            403, "ACCOUNT_NOT_ACTIVE", "This account isn't activated yet. Open the invite link in your email first."
        )

    if user.google_sub is None:
        user.google_sub = google_id  # saved by the commit in the route
        log.info("Linked %s to their Google account", user.username)
    return user
