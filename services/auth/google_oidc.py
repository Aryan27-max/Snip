"""Sign in with Google: talking to Google (OpenID Connect on top of OAuth 2.0).

The whole sign-in, and where each step lives:

    routes/auth/google_auth.py  GET /auth/google/start
        1. discovery()            ask Google where its endpoints are (fetched once, then cached)
        2. new_login()            make state, nonce and the PKCE verifier for this one sign-in
        3. authorization_url()    the Google link the browser is sent to
        → services/auth/google_login_cookie.py remembers state, nonce and verifier in a cookie

    ... the person picks an account at Google, and Google sends the browser back to
        /login/google?code=...&state=...  (the frontend page, GOOGLE_REDIRECT_URI)

    routes/auth/google_auth.py  POST /auth/google/callback  {code, state}
        4. exchange_code()        swap the code for tokens: server to server, with our client secret
        5. services/auth/google_id_token.py checks the ID token and reads who the person is
        6. find their Snip account and give them Snip's own JWT

OAuth 2.0 vs OpenID Connect, in one line each:
    OAuth 2.0       "Snip may do X with your Google data"   → an ACCESS token, for calling Google APIs
    OpenID Connect  "this person is alice@gmail.com"        → an ID token: a JWT signed by Google
Snip only needs the ID token. It never calls a Google API and never keeps Google's tokens.
"""

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

import config
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.auth.google_oidc")

SCOPES = "openid email profile"  # openid = "I want an ID token"; email + profile = put those inside it
HTTP_TIMEOUT_SECONDS = 10  # Google normally answers in well under a second


def ensure_configured() -> None:
    """Every Google route calls this first, so a missing setting gives a clear error, not a crash."""
    if not config.GOOGLE_CLIENT_ID or not config.GOOGLE_CLIENT_SECRET:
        raise AppError(
            503, "GOOGLE_NOT_CONFIGURED",
            "Google sign-in isn't set up: add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env, then restart uvicorn.",
        )


async def get_json(url: str) -> dict:
    """GET a JSON document from Google. Network trouble becomes a 502 instead of a crash."""
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as client:
            response = await client.get(url)
        response.raise_for_status()  # 4xx / 5xx → httpx.HTTPStatusError
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:  # ValueError: the answer wasn't JSON
        log.error("GET %s failed: %r", url, exc)
        raise AppError(502, "GOOGLE_UNREACHABLE", f"Couldn't reach Google ({type(exc).__name__}). Try again.") from exc
    if not isinstance(data, dict):
        log.error("GET %s answered JSON that isn't an object", url)
        raise AppError(502, "GOOGLE_BAD_RESPONSE", "Google sent an answer Snip doesn't understand. Try again.")
    return data


# ---------- 1. Discovery: ask Google where its endpoints are ----------
# https://accounts.google.com/.well-known/openid-configuration lists, among others:
#   authorization_endpoint  the sign-in page we send the browser to     (step 3)
#   token_endpoint          where the server swaps a code for tokens    (step 4)
#   jwks_uri                Google's public keys, to check ID tokens    (step 5)
#   issuer                  the "iss" every Google ID token must carry  (step 5)
# Reading them from here instead of hard-coding them is what the spec recommends.

DISCOVERY_CACHE_SECONDS = 24 * 60 * 60  # these URLs almost never change
_discovery: dict | None = None
_discovery_fetched_at = 0.0


async def discovery() -> dict:
    global _discovery, _discovery_fetched_at
    if _discovery is None or time.time() - _discovery_fetched_at > DISCOVERY_CACHE_SECONDS:
        document = await get_json(config.GOOGLE_DISCOVERY_URL)
        missing = [k for k in ("authorization_endpoint", "token_endpoint", "jwks_uri", "issuer") if not document.get(k)]
        if missing:  # don't cache a broken document
            log.error("Google's discovery document is missing %s", missing)
            raise AppError(502, "GOOGLE_BAD_RESPONSE", "Google's settings document is incomplete. Try again later.")
        _discovery, _discovery_fetched_at = document, time.time()
    return _discovery


# ---------- 2. The three random values for one sign-in ----------


@dataclass
class LoginSecrets:
    # state: comes back unchanged in the redirect. If it matches the cookie, the sign-in that
    #        returns is the one THIS browser started. Stops "login CSRF" (an attacker making you
    #        finish a sign-in they started, so you end up inside THEIR account).
    state: str
    # nonce: Google copies it into the ID token. If it matches, the token was made for THIS
    #        sign-in and isn't an old one being replayed.
    nonce: str
    # verifier (PKCE, "Proof Key for Code Exchange"): a secret that never leaves our server and the
    #        browser's cookie. Google only sees its SHA-256 hash (the "challenge") in step 3; in step 4
    #        we show the verifier itself. A code stolen from the address bar or a log is useless without it.
    verifier: str


def new_login() -> LoginSecrets:
    return LoginSecrets(
        state=secrets.token_urlsafe(32),
        nonce=secrets.token_urlsafe(32),
        verifier=secrets.token_urlsafe(64),  # 86 characters; PKCE allows 43 to 128
    )


def pkce_challenge(verifier: str) -> str:
    """The "S256" method: base64url( sha256(verifier) ), without the '=' padding (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


# ---------- 3. The link to Google's sign-in page ----------


async def authorization_url(login: LoginSecrets) -> str:
    params = {
        "response_type": "code",  # "send back a one-time code": the authorization code flow
        "client_id": config.GOOGLE_CLIENT_ID,  # which app is asking (public, not a secret)
        "redirect_uri": config.GOOGLE_REDIRECT_URI,  # where to send the browser back; must be registered
        "scope": SCOPES,
        "state": login.state,
        "nonce": login.nonce,
        "code_challenge": pkce_challenge(login.verifier),  # the hash only; the verifier stays with us
        "code_challenge_method": "S256",
        "prompt": "select_account",  # always show the account picker (handy with several Google accounts)
    }
    return f"{(await discovery())['authorization_endpoint']}?{urlencode(params)}"


# ---------- 4. Swap the code for tokens (server to server) ----------
# The browser brought the code back, but the code alone is worth nothing. Google only trades it
# for tokens when the request also carries our client SECRET (proves it's Snip's server) and the
# PKCE verifier (proves it's whoever started this sign-in). The secret never goes near the browser.


async def exchange_code(code: str, verifier: str) -> dict:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config.GOOGLE_REDIRECT_URI,  # must be the same one as in step 3
        "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "code_verifier": verifier,  # Google hashes it and compares with the challenge from step 3
    }
    token_endpoint = (await discovery())["token_endpoint"]
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as client:
            response = await client.post(token_endpoint, data=form)  # data= sends a form, as OAuth requires
    except httpx.HTTPError as exc:
        log.error("Code swap: couldn't reach Google: %r", exc)
        raise AppError(502, "GOOGLE_UNREACHABLE", f"Couldn't reach Google ({type(exc).__name__}). Try again.") from exc

    if response.status_code != 200:
        # Google explains what went wrong, e.g. {"error": "invalid_grant", "error_description": "Bad Request"}
        #   invalid_grant          the code was already used, has expired, or the verifier doesn't match
        #   invalid_client         GOOGLE_CLIENT_ID or GOOGLE_CLIENT_SECRET is wrong
        #   redirect_uri_mismatch  GOOGLE_REDIRECT_URI isn't the one used in step 3
        try:
            problem = response.json()
        except ValueError:
            problem = {}
        error = problem.get("error", f"HTTP {response.status_code}")
        detail = problem.get("error_description", "")
        log.warning("Google refused the code: %s %s (HTTP %s)", error, detail, response.status_code)
        raise AppError(
            400, "GOOGLE_CODE_REJECTED",
            f"Google refused the code: {error}{f' ({detail})' if detail else ''}. Start the Google sign-in again.",
        )

    try:
        tokens = response.json()  # {"access_token", "expires_in", "id_token", "scope", "token_type"}
    except ValueError as exc:
        log.error("Code swap: Google's 200 answer wasn't JSON")
        raise AppError(502, "GOOGLE_BAD_RESPONSE", "Google sent an answer Snip doesn't understand. Try again.") from exc
    if not isinstance(tokens, dict) or not isinstance(tokens.get("id_token"), str):
        log.error("Code swap: Google answered without an id_token")
        raise AppError(502, "GOOGLE_BAD_RESPONSE", "Google answered without an ID token. Is 'openid' in the scope?")
    return tokens
