"""Login with Snip, handshake 2: swap a one-time code for a signed ID token.

The app's SERVER (never the browser) posts the code with its client secret and its PKCE verifier.
Snip checks, in this order:

    1. client     client_id exists and SHA-256(client_secret) matches the stored hash   → else invalid_client
    2. code       exists, belongs to this client, not expired                           → else invalid_grant
                  (it's deleted as soon as it's found: a code works once, even if a later check fails)
    3. address    the same redirect_uri as in the authorize link                         → else invalid_grant
    4. PKCE       base64url(SHA-256(code_verifier)) == the code_challenge from the link  → else invalid_grant
    5. person     still active, and still on the project's list                          → else invalid_grant

Then it signs an ID token with Snip's private RSA key (services/auth/signing_keys.py). The app checks it
with the public key from /.well-known/jwks.json, exactly as Snip checks Google's ID tokens.
"""

import base64
import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import OAuthClient, OAuthCode, User
from database.tenant import SYSTEM, use_company_of
from services.org.cloud_projects import hash_secret
from services.auth.oauth_authorize import member_role
from services.auth.signing_keys import ALGORITHM, load_signing_key

VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}")  # RFC 7636: 43-128 "unreserved" characters


class OAuthError(Exception):
    """An error in the shape OAuth apps expect: {"error": "invalid_grant", "error_description": "…"}."""

    def __init__(self, status_code: int, error: str, description: str):
        super().__init__(description)
        self.status_code, self.error, self.description = status_code, error, description


def invalid_grant(description: str) -> OAuthError:
    return OAuthError(400, "invalid_grant", description)


def pkce_challenge(verifier: str) -> str:
    """What the app should have sent in the link: base64url(SHA-256(verifier)) without padding."""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


async def check_client(db: AsyncSession, client_id: str, client_secret: str) -> OAuthClient:
    # The app is the caller here, not a person: act as "system" inside the app's company (row-level security).
    if client_id:
        await use_company_of(db, "client", client_id, role=SYSTEM)
    project = await db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id)) if client_id else None
    # compare_digest takes the same time whether the first or last character differs.
    if project is None or not hmac.compare_digest(project.client_secret_hash, hash_secret(client_secret)):
        raise OAuthError(401, "invalid_client", "Unknown client_id or wrong client_secret.")
    return project


async def use_code(db: AsyncSession, project: OAuthClient, code: str, redirect_uri: str, verifier: str) -> tuple[OAuthCode, User]:
    """Finds the code, deletes it, and runs checks 2-5. Not committed here."""
    row = await db.scalar(select(OAuthCode).where(OAuthCode.code_hash == hashlib.sha256(code.encode()).hexdigest()))
    # Another app's code is treated as unknown, and left alone (so one app can't burn another's codes).
    if row is None or row.oauth_client_id != project.id:
        raise invalid_grant("The code is unknown or was already used.")
    await db.delete(row)  # used once, whatever happens next
    if datetime.now(timezone.utc) > row.expires_at:
        raise invalid_grant(f"The code expired. Codes work for {config.OAUTH_CODE_SECONDS} seconds: start the sign-in again.")
    if redirect_uri != row.redirect_uri:
        raise invalid_grant("redirect_uri must be the same address as in the authorize link.")
    if not VERIFIER_RE.fullmatch(verifier) or not hmac.compare_digest(pkce_challenge(verifier), row.code_challenge):
        raise invalid_grant("code_verifier doesn't match the code_challenge from the authorize link (PKCE).")
    user = await db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise invalid_grant("That Snip account isn't active any more.")
    if await member_role(db, project, user) is None:
        raise invalid_grant(f"That person was removed from {project.name}'s list.")
    return row, user


async def make_id_token(db: AsyncSession, project: OAuthClient, user: User, row: OAuthCode) -> str:
    """The signed ID token. Claims follow OpenID Connect; "role" is Snip's own (the person's tag on this app)."""
    key, jwk = load_signing_key()
    scopes = row.scope.split()
    now = datetime.now(timezone.utc)
    claims = {
        "iss": config.OAUTH_ISSUER,  # who made it: the app must check it equals Snip's issuer
        "sub": str(user.id),  # who it's about: Snip's permanent id for this person
        "aud": project.client_id,  # who it's for: the app must check it's its own client_id
        "iat": now,
        "exp": now + timedelta(minutes=config.OAUTH_ID_TOKEN_MINUTES),
        "nonce": row.nonce,  # the app must check it's the nonce it put in the link
        "role": await member_role(db, project, user),  # 'admin' or 'viewer'
    }
    if "email" in scopes:
        claims["email"] = user.email
        claims["email_verified"] = True  # the invite link proved the person owns the account's email
    if "profile" in scopes:
        claims["name"] = user.full_name
    return jwt.encode(claims, key, algorithm=ALGORITHM, headers={"kid": jwk["kid"]})
