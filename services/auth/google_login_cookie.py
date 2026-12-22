"""Sign in with Google: the cookie that remembers one sign-in while you're away at Google.

Between "Continue with Google" (GET /auth/google/start) and coming back (POST /auth/google/callback)
the server must remember three values: state, nonce and the PKCE verifier. Instead of a database
table, they travel in a cookie in the browser that started the sign-in:

    snip_google_login = a small JWT signed with JWT_SECRET: {aud, state, nonce, verifier, exp}

    signed      nobody can edit or forge it without JWT_SECRET
    HttpOnly    page JavaScript can't read it (so a script injected into the page can't steal it)
    SameSite    "lax": sent when you're on Snip, never on other sites' background requests
    Secure      sent over https only, when GOOGLE_REDIRECT_URI is https (ngrok). Plain http://localhost is allowed.
    10 minutes  then it's useless (GOOGLE_LOGIN_MINUTES)

It is signed, not encrypted: whoever holds the cookie can read the verifier. That's fine. It only
ever sits in the browser that started this sign-in, which is the one allowed to finish it.

The "aud" (audience) claim keeps it apart from Snip's login tokens, which are signed with the same
JWT_SECRET: this cookie isn't accepted as a Bearer token, and a Bearer token isn't accepted here.
"""

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Response

import config
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.auth.google_login_cookie")
from services.auth.google_oidc import LoginSecrets

COOKIE_NAME = "snip_google_login"
AUDIENCE = "snip:google-login"


def _cookie_options() -> dict:
    return {
        "httponly": True,
        "secure": config.GOOGLE_REDIRECT_URI.startswith("https://"),
        "samesite": "lax",
        "path": "/",
    }


def set_login_cookie(response: Response, login: LoginSecrets) -> None:
    expires = datetime.now(timezone.utc) + timedelta(minutes=config.GOOGLE_LOGIN_MINUTES)
    token = jwt.encode(
        {"aud": AUDIENCE, "state": login.state, "nonce": login.nonce, "verifier": login.verifier, "exp": expires},
        config.JWT_SECRET,
        algorithm="HS256",
    )
    response.set_cookie(COOKIE_NAME, token, max_age=config.GOOGLE_LOGIN_MINUTES * 60, **_cookie_options())


def read_login_cookie(cookie: str | None) -> LoginSecrets:
    if not cookie:
        raise AppError(
            400, "GOOGLE_LOGIN_EXPIRED",
            "No Google sign-in is in progress in this browser (the snip_google_login cookie is missing). Start again.",
        )
    try:
        data = jwt.decode(cookie, config.JWT_SECRET, algorithms=["HS256"], audience=AUDIENCE)
    except jwt.ExpiredSignatureError:
        raise AppError(
            400, "GOOGLE_LOGIN_EXPIRED",
            f"This Google sign-in took longer than {config.GOOGLE_LOGIN_MINUTES} minutes. Start again.",
        )
    except jwt.InvalidTokenError as exc:  # edited, signed with another secret, or not ours (aud)
        log.warning("Rejected a Google sign-in cookie: %s", exc.__class__.__name__)
        raise AppError(400, "GOOGLE_LOGIN_EXPIRED", "The Google sign-in cookie isn't valid. Start again.")
    try:
        return LoginSecrets(state=str(data["state"]), nonce=str(data["nonce"]), verifier=str(data["verifier"]))
    except KeyError as exc:  # signed by us but missing a value (e.g. made by an older version)
        log.warning("Google sign-in cookie is missing %s", exc)
        raise AppError(400, "GOOGLE_LOGIN_EXPIRED", "The Google sign-in cookie isn't valid. Start again.") from exc


def clear_login_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, **_cookie_options())
