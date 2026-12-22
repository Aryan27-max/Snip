"""Sign in with Google, step 5: check Google's ID token before believing a word of it.

An ID token is a JWT, just like Snip's own tokens, with one big difference in how it's signed:

    Snip's tokens   HS256   signed AND checked with one shared secret (JWT_SECRET in .env)
    Google's        RS256   signed with Google's PRIVATE key, checked with Google's PUBLIC keys

Google publishes its public keys as a "JWKS" (JSON Web Key Set) at the jwks_uri from discovery.
Each token's header says which key signed it ("kid"), and Google swaps keys every so often.

The checks, in the order they happen below (this is the checklist from the OpenID Connect spec):
    1. signature       made by one of Google's keys   → nobody forged or edited the token
    2. aud             is OUR client ID               → made for Snip, not for some other app
    3. exp / iat       not expired                    → fresh (60 seconds of leeway for clock drift)
    4. iss             is Google                      → issued by Google
    5. nonce           is the one in our cookie       → made for THIS sign-in, not replayed
    6. email_verified  is true                        → Google confirmed they own the email

The token reaches us straight from Google's token endpoint over HTTPS, so we could get away
with fewer checks, but checking everything is cheap and is what you'd do anywhere else.
"""

import secrets
import time

import jwt

import config
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.auth.google_id_token")
from services.auth.google_oidc import discovery, get_json

CLOCK_SKEW_SECONDS = 60  # our clock and Google's may disagree by a little

# ---------- Google's public keys (cached) ----------

KEYS_CACHE_SECONDS = 60 * 60
_keys: dict[str, jwt.PyJWK] = {}  # "kid" → the public key
_keys_fetched_at = 0.0


async def _load_keys() -> None:
    global _keys, _keys_fetched_at
    jwks = await get_json((await discovery())["jwks_uri"])  # {"keys": [{"kid": "...", "kty": "RSA", "n": ..., "e": ...}, ...]}
    keys = {}
    for key in jwks.get("keys", []):
        try:
            keys[key["kid"]] = jwt.PyJWK(key)
        except (KeyError, TypeError, jwt.PyJWKError) as exc:
            log.warning("Skipped a Google key we can't use: %r", exc)
            continue  # a key we can't use (no kid, unknown type): skip it
    _keys, _keys_fetched_at = keys, time.time()


async def signing_key(kid: str) -> jwt.PyJWK:
    too_old = time.time() - _keys_fetched_at > KEYS_CACHE_SECONDS
    if too_old or kid not in _keys:  # an unknown kid usually means Google has rotated its keys: fetch again
        await _load_keys()
    if kid not in _keys:
        log.warning("ID token signed with unknown key id %r", kid)
        raise AppError(401, "GOOGLE_TOKEN_INVALID", "The ID token was signed with a key Google doesn't publish.")
    return _keys[kid]


# ---------- The checks ----------


def _invalid(why: str) -> AppError:
    log.warning("Google ID token rejected: %s", why)
    return AppError(401, "GOOGLE_TOKEN_INVALID", f"Google's ID token failed a check: {why}.")


async def verify_id_token(id_token: str, expected_nonce: str) -> dict:
    """Returns the token's claims, e.g. {"sub": "1098...", "email": "alice@gmail.com", "name": "Alice", ...}."""
    try:
        kid = jwt.get_unverified_header(id_token).get("kid", "")  # reading the header is safe; trusting it isn't yet
    except (jwt.InvalidTokenError, TypeError, AttributeError):
        raise _invalid("it isn't a JWT")

    key = await signing_key(kid)

    try:
        claims = jwt.decode(
            id_token,
            key.key,
            algorithms=["RS256"],  # 1. only RS256; never "none", and never HS256 with a public key as the secret
            audience=config.GOOGLE_CLIENT_ID,  # 2. aud
            options={"require": ["iss", "sub", "aud", "exp", "iat"]},  # 3. these must exist; exp is checked
            leeway=CLOCK_SKEW_SECONDS,
        )
    except jwt.ExpiredSignatureError:
        raise _invalid("it has expired (exp)")
    except jwt.InvalidAudienceError:
        raise _invalid("it was made for a different app (aud)")
    except jwt.InvalidSignatureError:
        raise _invalid("the signature isn't Google's")
    except jwt.InvalidTokenError as exc:
        raise _invalid(str(exc))

    # 4. iss: Google writes its issuer both with and without "https://".
    issuer = (await discovery())["issuer"]  # "https://accounts.google.com"
    if claims["iss"] not in {issuer, issuer.removeprefix("https://")}:
        raise _invalid(f"it was issued by {claims['iss']}, not Google (iss)")

    # 5. nonce: compare_digest takes the same time whether the values match or not.
    if not secrets.compare_digest(str(claims.get("nonce", "")), expected_nonce):
        raise _invalid("the nonce isn't the one this sign-in sent (nonce)")

    # 6. email_verified: only then is "email" safe to match against our users.
    if not claims.get("email"):
        raise AppError(400, "GOOGLE_NO_EMAIL", "Google didn't share an email address. Allow email access and try again.")
    if claims.get("email_verified") not in (True, "true"):
        raise AppError(403, "GOOGLE_EMAIL_NOT_VERIFIED", f"Google hasn't verified {claims['email']}, so Snip can't trust it.")

    return claims
