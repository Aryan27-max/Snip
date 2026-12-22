"""Routes: the two public documents that make Snip a sign-in provider ("Login with Snip").

    GET /.well-known/openid-configuration   → the discovery document: Snip's endpoints and settings
    GET /.well-known/jwks.json              → Snip's public keys, to check ID token signatures

These are the Snip versions of what we read from Google in services/auth/google_oidc.py.
An app like XYZ reads the discovery document once, then knows where to send people and where
to get keys. Through Next.js both live under /api (OAUTH_ISSUER), e.g.
    http://localhost:3000/api/.well-known/openid-configuration

Nothing here needs a login or the database: anyone may read them.
"""

from fastapi import APIRouter, Response

import config
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from services.auth.signing_keys import ALGORITHM, public_jwks

router = APIRouter(prefix="/.well-known", tags=["login with snip"])
log = get_logger("routes.auth.oidc")


@router.get("/openid-configuration")
async def discovery(response: Response):
    response.headers["Cache-Control"] = "public, max-age=86400"  # apps may keep it for a day, like Google's
    return {
        "issuer": config.OAUTH_ISSUER,  # must equal "iss" in every ID token
        "authorization_endpoint": f"{config.APP_BASE_URL}/oauth/authorize",  # a frontend page: sign in + consent
        "token_endpoint": f"{config.OAUTH_ISSUER}/oauth/token",  # server to server: code → ID token
        "jwks_uri": f"{config.OAUTH_ISSUER}/.well-known/jwks.json",
        "response_types_supported": ["code"],  # only the authorization-code flow
        "grant_types_supported": ["authorization_code"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": [ALGORITHM],
        "scopes_supported": ["openid", "email", "profile"],
        "token_endpoint_auth_methods_supported": ["client_secret_post"],  # secret in the POST body
        "code_challenge_methods_supported": ["S256"],  # PKCE is required, plain is refused
        "claims_supported": ["iss", "sub", "aud", "exp", "iat", "nonce", "email", "email_verified", "name", "role"],
    }


@router.get("/jwks.json")
async def jwks(response: Response):
    try:
        keys = public_jwks()
    except AppError:
        raise  # 500 SIGNING_KEY_UNAVAILABLE, already logged
    except Exception as exc:
        raise await unexpected(None, "loading Snip's public keys", exc) from exc
    response.headers["Cache-Control"] = "public, max-age=3600"  # an hour, like we cache Google's keys
    return keys
