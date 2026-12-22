"""Snip's signing key: the RSA key pair Snip uses to sign ID tokens for "Login with Snip".

    private key → stays on the server (a PEM file). Signs ID tokens (phase 4).
    public key  → published at /.well-known/jwks.json so apps like XYZ can check those signatures.

This is the same trick Google uses on us: services/auth/google_id_token.py checks Google's tokens
against Google's public keys. Now Snip plays Google's part.

The key file is made automatically the first time it's needed (2048-bit RSA, readable only by
you), and kept in keys/, which git ignores. Delete the file to rotate: a new key is made on the
next start, and every ID token signed with the old key stops verifying.

"kid" (key id) names the key so apps know which public key to use. It's the RFC 7638 thumbprint:
SHA-256 of the public key's numbers, so the same key always gets the same kid, with no table needed.
"""

import base64
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import config
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.auth.signing_keys")

ALGORITHM = "RS256"  # RSA signature with SHA-256: the algorithm Google uses too


def b64url_uint(number: int) -> str:
    """A big number as base64url without padding: how JWKs write the RSA numbers n and e."""
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def key_path() -> Path:
    path = Path(config.OAUTH_SIGNING_KEY_FILE)
    if not path.is_absolute():  # a relative path in .env means "inside the project folder"
        path = Path(__file__).parents[2] / path
    return path


def create_key_file(path: Path) -> None:
    """Make a new private key and save it. O_EXCL: if two processes race, only one file is written."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # 0o600: only you can read it
    except FileExistsError:
        return  # another process just made it: use theirs
    with os.fdopen(fd, "wb") as file:
        file.write(pem)
    log.warning("No signing key found: made a new one at %s", path)


@lru_cache(maxsize=1)
def load_signing_key() -> tuple[rsa.RSAPrivateKey, dict]:
    """Returns (private key, public JWK). Read once, then kept in memory."""
    path = key_path()
    try:
        if not path.exists():
            create_key_file(path)
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        log.error("Can't load the signing key at %s: %s", path, exc)
        raise AppError(500, "SIGNING_KEY_UNAVAILABLE", "Snip's signing key couldn't be loaded.") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        log.error("The signing key at %s isn't an RSA key", path)
        raise AppError(500, "SIGNING_KEY_UNAVAILABLE", "Snip's signing key isn't an RSA key.")

    numbers = key.public_key().public_numbers()
    public = {"e": b64url_uint(numbers.e), "kty": "RSA", "n": b64url_uint(numbers.n)}
    # RFC 7638 thumbprint: the required members, sorted, no spaces, then SHA-256.
    thumbprint = hashlib.sha256(json.dumps(public, separators=(",", ":"), sort_keys=True).encode()).digest()
    kid = base64.urlsafe_b64encode(thumbprint).rstrip(b"=").decode()
    jwk = {**public, "kid": kid, "use": "sig", "alg": ALGORITHM}
    log.info("Signing key loaded (kid %s)", kid)
    return key, jwk


def public_jwks() -> dict:
    """The JSON Web Key Set apps download: {"keys": [ {kty, n, e, kid, use, alg} ]}. Public parts only."""
    _, jwk = load_signing_key()
    return {"keys": [jwk]}
