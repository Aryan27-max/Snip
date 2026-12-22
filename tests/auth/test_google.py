"""Sign in with Google, with Google itself swapped out.

Google's parts (the sign-in cookie, the code swap, the ID token check) are replaced by stand-ins that
say "this is the Google account with this sub and email". Everything after that is the real code:
matching the Snip account, the session, and the emailed code that admins still need after Google.
"""

import pytest

import routes.auth.google_auth
from helpers import api, one, sql
from services.auth.google_login_cookie import LoginSecrets


@pytest.fixture
def google(monkeypatch):
    """Makes Google 'say' the person is whoever claims['email'] is. Returns the captured emails."""
    state = {"claims": {}, "codes": []}

    async def fake_exchange(code, verifier):
        return {"id_token": "stand-in"}

    async def fake_verify(id_token, nonce):
        return state["claims"]

    async def fake_code(user, code, purpose="signin"):
        state["codes"].append((user.email, code, purpose))

    monkeypatch.setattr(routes.auth.google_auth, "ensure_configured", lambda: None)
    monkeypatch.setattr(routes.auth.google_auth, "read_login_cookie", lambda cookie: LoginSecrets(state="s", nonce="n", verifier="v"))
    monkeypatch.setattr(routes.auth.google_auth, "exchange_code", fake_exchange)
    monkeypatch.setattr(routes.auth.google_auth, "verify_id_token", fake_verify)
    monkeypatch.setattr(routes.auth.google_auth, "send_otp_email", fake_code)
    return state


def callback(browser, google, email, sub="google-123"):
    google["claims"] = {"sub": sub, "email": email}
    return browser.post("/auth/google/callback", json={"code": "c", "state": "s"})


def test_a_member_is_signed_in_by_google_alone(google):
    browser = api()
    response = callback(browser, google, "dev@sniptest.in")
    assert response.status_code == 200, response.text
    assert response.json()["session"]["signed_in_with"] == "google" and google["codes"] == []
    assert browser.get("/auth/me").json()["user"]["email"] == "dev@sniptest.in"
    assert one("SELECT google_sub FROM users WHERE id = 3") == "google-123"  # linked for next time


def test_an_admin_needs_an_emailed_code_after_google(google):
    browser = api()
    response = callback(browser, google, "riya@sniptest.in")
    body = response.json()
    assert response.status_code == 200 and body["otp_required"] is True and body["step"] == "google"
    assert "snip_session" not in response.headers.get("set-cookie", "")  # not signed in yet
    (to, code, purpose), = google["codes"]
    assert (to, purpose) == ("riya@sniptest.in", "google_step")

    # The code from Google's step is refused as a password second step, and the other way round.
    wrong_step = browser.post("/auth/login/verify", json={"email": "riya@sniptest.in", "otp": code, "step": "password"})
    assert wrong_step.status_code == 400
    done = browser.post("/auth/login/verify", json={"email": "riya@sniptest.in", "otp": code, "step": "google"})
    assert done.status_code == 200 and done.json()["session"]["signed_in_with"] == "google+code"


def test_google_cant_sign_in_someone_without_an_active_account(google):
    assert callback(api(), google, "nobody@sniptest.in").status_code == 404
    assert callback(api(), google, "ina@sniptest.in", sub="google-ina").status_code == 403
    assert one("SELECT count(*) FROM sessions") == 0


def test_a_linked_account_cant_be_taken_over_by_another_google_account(google):
    sql("UPDATE users SET google_sub = 'google-original' WHERE id = 3")
    response = callback(api(), google, "dev@sniptest.in", sub="google-someone-else")
    assert response.status_code == 409 and one("SELECT count(*) FROM sessions") == 0
