"""Phase 1: the public documents apps read. GET /.well-known/openid-configuration and /.well-known/jwks.json."""

import base64
import hashlib
import json
import os
import stat

import config
from helpers import ISSUER, api


def test_discovery_lists_the_right_addresses_and_only_safe_options():
    response = api().get("/.well-known/openid-configuration")
    assert response.status_code == 200
    doc = response.json()
    assert doc["issuer"] == ISSUER
    assert doc["authorization_endpoint"] == "http://localhost:3000/oauth/authorize"  # the frontend page
    assert doc["token_endpoint"] == f"{ISSUER}/oauth/token"
    assert doc["jwks_uri"] == f"{ISSUER}/.well-known/jwks.json"
    assert doc["response_types_supported"] == ["code"]  # no implicit flow (tokens in the address bar)
    assert doc["code_challenge_methods_supported"] == ["S256"]  # no "plain" PKCE
    assert doc["id_token_signing_alg_values_supported"] == ["RS256"]
    assert doc["token_endpoint_auth_methods_supported"] == ["client_secret_post"]
    assert "max-age" in response.headers["cache-control"]


def test_jwks_has_the_public_key_and_never_the_private_parts():
    response = api().get("/.well-known/jwks.json")
    keys = response.json()["keys"]
    assert len(keys) == 1
    key = keys[0]
    assert key["kty"] == "RSA" and key["alg"] == "RS256" and key["use"] == "sig"
    assert not {"d", "p", "q", "dp", "dq", "qi"} & set(key)  # the private numbers
    assert "max-age" in response.headers["cache-control"]


def test_key_id_is_the_rfc7638_thumbprint():
    key = api().get("/.well-known/jwks.json").json()["keys"][0]
    canonical = json.dumps({"e": key["e"], "kty": "RSA", "n": key["n"]}, separators=(",", ":"), sort_keys=True)
    thumbprint = base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest()).rstrip(b"=").decode()
    assert key["kid"] == thumbprint
    assert api().get("/.well-known/jwks.json").json()["keys"][0]["kid"] == thumbprint  # stable


def test_private_key_file_is_readable_only_by_its_owner():
    api().get("/.well-known/jwks.json")  # makes the key on first use
    mode = stat.S_IMODE(os.stat(config.OAUTH_SIGNING_KEY_FILE).st_mode)
    assert mode == 0o600
