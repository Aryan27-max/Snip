"""Phase 4: POST /oauth/token. Swapping the one-time code for Snip's ID token.
Mostly attacks: stolen codes, replayed codes, wrong secrets, another app's credentials."""

import jwt
import pytest

from helpers import ISSUER, OTHER, OTHER_SECRET, XYZ, XYZ_REDIRECT_2, api, get_code, one, signed_in, snip_public_key, sql, swap


@pytest.fixture
def riya():
    return signed_in("riya@sniptest.in")


def read_id_token(response, audience=XYZ) -> dict:
    """Checks the ID token the way an app must: RS256 signature with Snip's public key, iss, aud, exp."""
    assert response.status_code == 200, response.text
    return jwt.decode(response.json()["id_token"], snip_public_key(), algorithms=["RS256"], audience=audience, issuer=ISSUER)


# ---------- The good path ----------
def test_code_becomes_a_signed_id_token(riya):
    code, verifier = get_code(riya)
    response = swap(code, verifier)
    body = response.json()
    assert set(body) == {"id_token", "expires_in", "scope"} and body["expires_in"] == 600
    assert response.headers["cache-control"] == "no-store" and response.headers["pragma"] == "no-cache"
    header = jwt.get_unverified_header(body["id_token"])
    assert header["alg"] == "RS256" and header["kid"] == api().get("/.well-known/jwks.json").json()["keys"][0]["kid"]
    claims = read_id_token(response)
    assert claims["sub"] == "1" and claims["nonce"] == "nonce-1" and claims["role"] == "admin"
    assert claims["email"] == "riya@sniptest.in" and claims["email_verified"] is True and claims["name"] == "Riya Kapoor"
    assert claims["exp"] - claims["iat"] == 600
    assert one("SELECT count(*) FROM oauth_codes") == 0


def test_the_token_is_useless_to_another_app(riya):
    code, verifier = get_code(riya)
    with pytest.raises(jwt.InvalidAudienceError):
        read_id_token(swap(code, verifier), audience=OTHER)


def test_viewers_get_role_viewer():
    meera = signed_in("meera@sniptest.in")
    claims = read_id_token(swap(*get_code(meera)))
    assert claims["role"] == "viewer" and claims["sub"] == "2"


@pytest.mark.parametrize("scope, has_email, has_name", [("openid", False, False), ("openid email", True, False), ("openid profile", False, True)])
def test_claims_follow_the_scopes(riya, scope, has_email, has_name):
    claims = read_id_token(swap(*get_code(riya, scope=scope)))
    assert ("email" in claims) == has_email and ("name" in claims) == has_name and claims["role"] == "admin"


# ---------- Stolen and replayed codes ----------
def test_a_code_works_once(riya):
    code, verifier = get_code(riya)
    assert swap(code, verifier).status_code == 200
    replay = swap(code, verifier)
    assert replay.status_code == 400 and replay.json()["error"] == "invalid_grant"


def test_a_stolen_code_without_the_verifier_is_useless_and_burnt(riya):
    """The attacker saw the code in the address bar, but the verifier never left the app's server."""
    code, verifier = get_code(riya)
    stolen = swap(code, "a" * 50)
    assert stolen.json()["error"] == "invalid_grant" and "PKCE" in stolen.json()["error_description"]
    assert swap(code, verifier).json()["error"] == "invalid_grant"  # the real app can't use it either now


@pytest.mark.parametrize("verifier", ["short", "x" * 129, "has spaces" * 5])
def test_malformed_verifiers_are_refused(riya, verifier):
    code, _ = get_code(riya)
    assert swap(code, verifier).json()["error"] == "invalid_grant"


def test_the_redirect_address_must_match_the_one_in_the_link(riya):
    code, verifier = get_code(riya)
    response = swap(code, verifier, redirect_uri=XYZ_REDIRECT_2)  # also listed on XYZ, but not the one used
    assert response.json()["error"] == "invalid_grant" and "redirect_uri" in response.json()["error_description"]


def test_expired_codes_are_refused(riya):
    code, verifier = get_code(riya)
    sql("UPDATE oauth_codes SET expires_at = now() - interval '1 second'")
    response = swap(code, verifier)
    assert response.json()["error"] == "invalid_grant" and "expired" in response.json()["error_description"]


def test_made_up_codes_are_refused():
    assert swap("made-up-code", "y" * 50).json()["error"] == "invalid_grant"


def test_removed_from_the_list_between_allow_and_swap(riya):
    code, verifier = get_code(riya)
    sql("DELETE FROM project_members WHERE user_id = 1")
    response = swap(code, verifier)
    assert response.json()["error"] == "invalid_grant" and "removed" in response.json()["error_description"]


def test_deactivated_between_allow_and_swap(riya):
    code, verifier = get_code(riya)
    sql("UPDATE users SET is_active = false WHERE id = 1")
    assert swap(code, verifier).json()["error"] == "invalid_grant"


# ---------- Who is asking (the client) ----------
def test_wrong_secret_is_invalid_client_and_leaves_the_code(riya):
    code, verifier = get_code(riya)
    response = swap(code, verifier, secret="guess")
    assert response.status_code == 401 and response.json()["error"] == "invalid_client" and "WWW-Authenticate" in response.headers
    assert swap(code, verifier, client_id="snip_doesnotexist000000000000").status_code == 401
    assert one("SELECT count(*) FROM oauth_codes") == 1  # a stranger can't burn the real app's code
    assert swap(code, verifier).status_code == 200


def test_another_apps_own_credentials_cannot_take_xyzs_code(riya):
    """Other is a real Snip app with a real secret, but the code was made for XYZ."""
    code, verifier = get_code(riya)
    response = swap(code, verifier, client_id=OTHER, secret=OTHER_SECRET)
    assert response.status_code == 400 and response.json()["error"] == "invalid_grant"
    assert swap(code, verifier).status_code == 200  # XYZ's code is still XYZ's


# ---------- The shape of the request ----------
def test_json_bodies_are_refused(riya):
    code, _ = get_code(riya)
    response = api().post("/oauth/token", json={"grant_type": "authorization_code", "code": code})
    assert response.status_code == 400 and response.json()["error"] == "invalid_request"


def test_missing_fields_are_named(riya):
    code, _ = get_code(riya)
    response = api().post("/oauth/token", data={"grant_type": "authorization_code", "code": code})
    assert response.json()["error"] == "invalid_request" and "client_secret" in response.json()["error_description"]


def test_only_the_authorization_code_grant(riya):
    code, verifier = get_code(riya)
    assert swap(code, verifier, grant_type="password").json()["error"] == "unsupported_grant_type"


def test_repeated_fields_are_refused_and_dont_burn_the_code(riya):
    code, verifier = get_code(riya)
    body = f"grant_type=authorization_code&code={code}&code=other&redirect_uri=a&client_id={XYZ}&client_secret=s&code_verifier={verifier}"
    response = api().post("/oauth/token", content=body, headers={"content-type": "application/x-www-form-urlencoded"})
    assert response.json()["error"] == "invalid_request" and "more than once" in response.json()["error_description"]
    assert one("SELECT count(*) FROM oauth_codes") == 1
