"""Phase 3: Snip's authorize page. GET /oauth/authorize/check, POST /oauth/session, POST /oauth/authorize, POST /oauth/logout.
Mostly attacks: links that point the code somewhere else, forged or stolen session cookies, people not on the list."""

import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest

import config
from helpers import LOGIN_CODE, OTHER_REDIRECT, XYZ_REDIRECT, XYZ_REDIRECT_2, api, authorize_request, bearer, one, put_login_code, sha256, signed_in, sql


def query_of(redirect: str) -> dict:
    return {key: values[0] for key, values in parse_qs(urlsplit(redirect).query).items()}


# ---------- The link itself ----------
@pytest.mark.parametrize(
    "change, error",
    [
        ({"client_id": ""}, "OAUTH_CLIENT_INVALID"),
        ({"client_id": "snip_doesnotexist000000000000"}, "OAUTH_CLIENT_INVALID"),
        ({"redirect_uri": "https://evil.example.com/steal"}, "REDIRECT_URI_MISMATCH"),  # send the code to an attacker
        ({"redirect_uri": XYZ_REDIRECT + "/"}, "REDIRECT_URI_MISMATCH"),  # exact match only: no trailing slash
        ({"redirect_uri": XYZ_REDIRECT + "?next=https://evil.example.com"}, "REDIRECT_URI_MISMATCH"),  # no extra query
        ({"redirect_uri": "HTTP://LOCALHOST:3002/login/snip"}, "REDIRECT_URI_MISMATCH"),
        ({"redirect_uri": OTHER_REDIRECT}, "REDIRECT_URI_MISMATCH"),  # another project's address
        ({"redirect_uri": ""}, "REDIRECT_URI_MISMATCH"),
        ({"response_type": "token"}, "OAUTH_REQUEST_INVALID"),  # implicit flow: token in the address bar
        ({"scope": "email"}, "OAUTH_REQUEST_INVALID"),  # no openid
        ({"scope": "openid admin"}, "OAUTH_REQUEST_INVALID"),  # a scope we don't offer
        ({"state": ""}, "OAUTH_REQUEST_INVALID"),
        ({"state": "x" * 501}, "OAUTH_REQUEST_INVALID"),
        ({"nonce": ""}, "OAUTH_REQUEST_INVALID"),
        ({"code_challenge_method": "plain"}, "OAUTH_REQUEST_INVALID"),  # plain PKCE shows the verifier itself
        ({"code_challenge_method": ""}, "OAUTH_REQUEST_INVALID"),
        ({"code_challenge": "too-short"}, "OAUTH_REQUEST_INVALID"),
    ],
)
def test_bad_links_are_refused(change, error):
    params, _ = authorize_request()
    response = api().get("/oauth/authorize/check", params={**params, **change})
    assert response.status_code == 400 and response.json()["error"] == error


def test_an_unlisted_address_never_gets_a_redirect_even_on_deny():
    """Otherwise Snip would be an 'open redirect': a trusted link that bounces people to any site."""
    params, _ = authorize_request(redirect_uri="https://evil.example.com/phish")
    response = api().post("/oauth/authorize", json={**params, "approve": False})
    assert response.status_code == 400 and "redirect" not in response.json()


def test_a_good_link_names_the_project_and_its_company():
    params, _ = authorize_request()
    body = api().get("/oauth/authorize/check", params=params).json()
    assert body["project"] == {"name": "XYZ", "company": "Snip Test Co"}
    assert body["scopes"] == ["openid", "email", "profile"] and body["user"] is None


# ---------- Signing in on the page (the Snip session) ----------
def test_wrong_code_gives_no_session():
    put_login_code(1)
    response = api().post("/oauth/session", json={"email": "riya@sniptest.in", "otp": "000000"})
    assert response.status_code == 401 and "snip_session" not in response.headers.get("set-cookie", "")


def test_session_cookie_is_httponly_lax_and_the_code_is_used_up():
    put_login_code(1)
    response = api().post("/oauth/session", json={"email": "riya@sniptest.in", "otp": LOGIN_CODE})
    cookie = response.headers["set-cookie"].lower()
    assert "snip_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "access_token" not in response.text  # no Bearer token handed to the page
    assert one("SELECT count(*) FROM login_otps WHERE user_id = 1") == 0
    again = api().post("/oauth/session", json={"email": "riya@sniptest.in", "otp": LOGIN_CODE})
    assert again.status_code == 400 and again.json()["error"] == "OTP_NOT_REQUESTED"  # the code is gone


def test_inactive_people_cannot_sign_in():
    put_login_code(5)
    response = api().post("/oauth/session", json={"email": "ina@sniptest.in", "otp": LOGIN_CODE})
    assert response.status_code in (401, 403) and "snip_session" not in response.headers.get("set-cookie", "")


def check_with_cookie(value: str) -> dict:
    params, _ = authorize_request()
    browser = api()
    browser.cookies.set("snip_session", value)
    return browser.get("/oauth/authorize/check", params=params).json()


def test_forged_and_stolen_looking_cookies_are_ignored():
    now = int(time.time())
    cases = {
        "garbage": "not-a-jwt",
        "signed with another secret": jwt.encode({"aud": "snip:session", "sub": "1", "exp": now + 60}, "someone-elses-secret-0123456789abcdef", "HS256"),
        "expired": jwt.encode({"aud": "snip:session", "sub": "1", "exp": now - 5}, config.JWT_SECRET, "HS256"),
        "no audience": jwt.encode({"sub": "1", "exp": now + 60}, config.JWT_SECRET, "HS256"),
        "alg none": jwt.encode({"aud": "snip:session", "sub": "1", "exp": now + 60}, None, "none"),
    }
    for name, value in cases.items():
        assert check_with_cookie(value)["user"] is None, name


def test_snips_bearer_token_is_not_a_session_and_the_session_is_not_a_bearer_token():
    assert check_with_cookie(bearer(1)["Authorization"].removeprefix("Bearer "))["user"] is None
    session = signed_in("riya@sniptest.in").cookies["snip_session"]
    assert api().get("/auth/me", headers={"Authorization": f"Bearer {session}"}).status_code == 401


def test_a_bad_cookie_is_cleared():
    params, _ = authorize_request()
    browser = api()
    browser.cookies.set("snip_session", "not-a-jwt")
    response = browser.get("/oauth/authorize/check", params=params)
    assert 'snip_session=""' in response.headers.get("set-cookie", "")


def test_deactivating_someone_ends_their_session():
    riya = signed_in("riya@sniptest.in")
    sql("UPDATE users SET is_active = false WHERE id = 1")
    params, _ = authorize_request()
    assert riya.get("/oauth/authorize/check", params=params).json()["user"] is None


def test_logout_ends_the_session():
    riya = signed_in("riya@sniptest.in")
    assert riya.post("/oauth/logout").status_code == 200
    params, _ = authorize_request()
    assert riya.get("/oauth/authorize/check", params=params).json()["user"] is None


# ---------- Allow / Deny ----------
def test_allow_needs_a_session():
    params, _ = authorize_request()
    response = api().post("/oauth/authorize", json={**params, "approve": True})
    assert response.status_code == 401 and response.json()["error"] == "SESSION_MISSING"


def test_allow_sends_a_hashed_60_second_code_back_with_the_same_state():
    riya = signed_in("riya@sniptest.in")
    params, _ = authorize_request(state="my-state")
    response = riya.post("/oauth/authorize", json={**params, "approve": True})
    redirect = response.json()["redirect"]
    assert redirect.startswith(XYZ_REDIRECT + "?")
    query = query_of(redirect)
    assert query["state"] == "my-state" and len(query["code"]) >= 40
    row = sql("SELECT redirect_uri, code_challenge, nonce, extract(epoch FROM expires_at - created_at)::int "
              "FROM oauth_codes WHERE code_hash = :h", h=sha256(query["code"]))
    assert row == [(XYZ_REDIRECT, params["code_challenge"], "nonce-1", 60)]
    assert one("SELECT count(*) FROM oauth_codes WHERE code_hash = :c", c=query["code"]) == 0  # never stored as is


def test_the_addresss_own_query_is_kept():
    riya = signed_in("riya@sniptest.in")
    params, _ = authorize_request(redirect_uri=XYZ_REDIRECT_2)
    query = query_of(riya.post("/oauth/authorize", json={**params, "approve": True}).json()["redirect"])
    assert query["from"] == "snip" and "code" in query


def test_consent_is_remembered_once():
    riya = signed_in("riya@sniptest.in")
    params, _ = authorize_request()
    assert riya.get("/oauth/authorize/check", params=params).json()["consented"] is False
    riya.post("/oauth/authorize", json={**params, "approve": True})
    riya.post("/oauth/authorize", json={**params, "approve": True})
    assert riya.get("/oauth/authorize/check", params=params).json()["consented"] is True
    assert one("SELECT count(*) FROM oauth_consents WHERE user_id = 1") == 1


def test_deny_sends_access_denied_and_no_code():
    for browser in (api(), signed_in("riya@sniptest.in")):
        params, _ = authorize_request(state="s-9")
        query = query_of(browser.post("/oauth/authorize", json={**params, "approve": False}).json()["redirect"])
        assert query["error"] == "access_denied" and query["state"] == "s-9" and "code" not in query
    assert one("SELECT count(*) FROM oauth_codes") == 0


def test_people_not_on_the_list_get_no_code():
    dev = signed_in("dev@sniptest.in")
    params, _ = authorize_request()
    body = dev.get("/oauth/authorize/check", params=params).json()
    assert body["allowed"] is False and body["role"] is None
    response = dev.post("/oauth/authorize", json={**params, "approve": True})
    assert response.status_code == 403 and response.json()["error"] == "NOT_ALLOWED"
    assert one("SELECT count(*) FROM oauth_codes") == 0


def test_another_companys_member_gets_no_code_for_xyz():
    olga = signed_in("olga@otherco.in")
    params, _ = authorize_request()
    assert olga.post("/oauth/authorize", json={**params, "approve": True}).status_code == 403


def test_old_codes_are_tidied_up():
    sql("INSERT INTO oauth_codes(oauth_client_id, user_id, code_hash, redirect_uri, code_challenge, nonce, created_at, expires_at) "
        "VALUES (1, 1, 'old', 'u', 'c', 'n', now() - interval '5 minutes', now() - interval '4 minutes')")
    riya = signed_in("riya@sniptest.in")
    params, _ = authorize_request()
    riya.post("/oauth/authorize", json={**params, "approve": True})
    assert one("SELECT count(*) FROM oauth_codes WHERE code_hash = 'old'") == 0
