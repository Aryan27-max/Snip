"""Login with Snip, handshake 1: check an app's sign-in request, and hand back a one-time code.

An app (like XYZ) sends the browser to Snip's authorize page with:

    response_type=code               the only kind Snip supports
    client_id=snip_…                 which project (app) is asking
    redirect_uri=…                   where to send the browser back; must be one of the project's, EXACTLY
    scope=openid email profile       openid is required; email and profile are optional
    state=…                          the app's random value; Snip hands it back untouched
    nonce=…                          the app's random value; Snip copies it into the ID token (phase 4)
    code_challenge=…                 base64url(SHA-256(verifier)): 43 characters
    code_challenge_method=S256       the only method Snip accepts (no "plain")

Checks happen in this order, and the first two matter most: until client_id and redirect_uri are
both proven, Snip must NOT send the browser anywhere, or anyone could use Snip to bounce people
(and codes) to their own site. Every problem is shown on Snip's own page.
"""

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import Company, OAuthClient, OAuthCode, OAuthConsent, OAuthRedirectUri, ProjectMember, User
from database.tenant import use_company_of
from middleware.errors import AppError

SUPPORTED_SCOPES = ("openid", "email", "profile")
CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}")  # SHA-256 is 32 bytes → 43 base64url characters, no padding


class AuthorizeParams(BaseModel):
    """The values in the authorize link. All strings with "" defaults, so a missing one gets
    our own clear message (OAUTH_REQUEST_INVALID) instead of a generic validation error."""

    response_type: str = ""
    client_id: str = ""
    redirect_uri: str = ""
    scope: str = ""
    state: str = ""
    nonce: str = ""
    code_challenge: str = ""
    code_challenge_method: str = ""


def bad_request(message: str) -> AppError:
    return AppError(400, "OAUTH_REQUEST_INVALID", message)


async def check_request(db: AsyncSession, params: AuthorizeParams) -> tuple[OAuthClient, list[str]]:
    """Returns (project, scopes) or raises. See the module docstring for the order."""
    # 1. Which app? Unknown → stop here and never redirect.
    #    Look inside the app's company only (row-level security); signing in later switches to the person.
    if params.client_id:
        await use_company_of(db, "client", params.client_id)
    project = await db.scalar(select(OAuthClient).where(OAuthClient.client_id == params.client_id)) if params.client_id else None
    if project is None:
        raise AppError(400, "OAUTH_CLIENT_INVALID", "This app isn't registered with Snip (unknown client_id).")

    # 2. Back to where? Must be one of the project's addresses, character for character.
    listed = await db.scalar(
        select(OAuthRedirectUri.id).where(
            OAuthRedirectUri.oauth_client_id == project.id, OAuthRedirectUri.uri == params.redirect_uri
        )
    ) if params.redirect_uri else None
    if listed is None:
        raise AppError(
            400, "REDIRECT_URI_MISMATCH",
            f"The redirect address isn't one of {project.name}'s addresses in Snip Cloud, so Snip won't send you there.",
        )

    # 3. The rest of the request.
    if params.response_type != "code":
        raise bad_request("response_type must be 'code'.")
    scopes = params.scope.split()
    if "openid" not in scopes:
        raise bad_request("scope must include 'openid'.")
    unknown = [s for s in scopes if s not in SUPPORTED_SCOPES]
    if unknown:
        raise bad_request(f"Snip doesn't support the scope '{unknown[0]}'. Use openid, email and profile.")
    if not 1 <= len(params.state) <= 500:
        raise bad_request("state is required (1-500 characters): the app's random value against forged sign-ins.")
    if not 1 <= len(params.nonce) <= 255:
        raise bad_request("nonce is required (1-255 characters): it goes into the ID token against replays.")
    if params.code_challenge_method != "S256":
        raise bad_request("code_challenge_method must be 'S256'. Snip requires PKCE and doesn't accept 'plain'.")
    if not CHALLENGE_RE.fullmatch(params.code_challenge):
        raise bad_request("code_challenge must be base64url(SHA-256(verifier)): 43 characters of A-Z a-z 0-9 - _.")
    return project, list(dict.fromkeys(scopes))  # in order, without repeats


async def member_role(db: AsyncSession, project: OAuthClient, user: User) -> str | None:
    """The person's tag on this project ('admin' or 'viewer'), or None if they aren't on the allowlist."""
    return await db.scalar(
        select(ProjectMember.role).where(ProjectMember.oauth_client_id == project.id, ProjectMember.user_id == user.id)
    )


async def has_consented(db: AsyncSession, project: OAuthClient, user: User) -> bool:
    return bool(
        await db.scalar(
            select(OAuthConsent.id).where(OAuthConsent.oauth_client_id == project.id, OAuthConsent.user_id == user.id)
        )
    )


async def owner_company_name(db: AsyncSession, project: OAuthClient) -> str:
    return await db.scalar(select(Company.name).where(Company.id == project.company_id))


def with_query(uri: str, values: dict[str, str]) -> str:
    """Adds values to an address's query, keeping any it already has:
    https://xyz.com/cb?x=1 + {code, state} → https://xyz.com/cb?x=1&code=…&state=…"""
    parts = urlsplit(uri)
    query = parse_qsl(parts.query, keep_blank_values=True) + list(values.items())
    return urlunsplit(parts._replace(query=urlencode(query)))


async def issue_code(db: AsyncSession, project: OAuthClient, user: User, params: AuthorizeParams, scopes: list[str]) -> str:
    """Saves a one-time code (only its hash) tied to everything the swap must match. Not committed here."""
    now = datetime.now(timezone.utc)
    await db.execute(delete(OAuthCode).where(OAuthCode.expires_at < now))  # tidy up codes nobody used
    code = secrets.token_urlsafe(32)
    db.add(
        OAuthCode(
            oauth_client_id=project.id,
            user_id=user.id,
            code_hash=hashlib.sha256(code.encode()).hexdigest(),
            redirect_uri=params.redirect_uri,
            code_challenge=params.code_challenge,
            nonce=params.nonce,
            scope=" ".join(scopes),
            created_at=now,
            expires_at=now + timedelta(seconds=config.OAUTH_CODE_SECONDS),
        )
    )
    return code
