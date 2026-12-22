"""Phase 3: sessions and sign-in hardening.

    sessions     a row per signed-in browser, the secret only in an httpOnly cookie, hashed in the table;
                 hard end, idle end, sign out, sign out everywhere, deactivation
    CSRF         anything that changes data needs X-CSRF-Token made for that very session
    sign-in      password alone (not admins) · emailed code alone (not admins) · admins: password + code
    generic      wrong email, wrong password, inactive: the same answer; asking for a code: the same answer
    codes        10 minutes, 5 tries, one purpose each: a code for one thing never works for another
    passwords    12+ characters, not common, not about you; a reset signs you out everywhere
    reset        forgot password by code · an admin's 30-minute reset link
    worker       cleans up ended sessions and expired codes
    migration    0008 down and up

No email leaves the tests: the send functions are swapped for ones that remember what they'd have sent.
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import config
import routes.auth.auth
import routes.auth.password
import routes.org.users
from helpers import PASSWORD, api, as_user, csrf_for, new_session, one, put_login_code, set_password, sha256, signed_in, sql
from services.cleanup import remove_expired

ROOT = Path(__file__).resolve().parents[2]
RIYA, MEERA, DEV, OLGA, INA = 1, 2, 3, 4, 5  # admin, coordinator, member, other company's admin, inactive


@pytest.fixture
def outbox(monkeypatch):
    sent = {"codes": [], "links": [], "changed": []}

    async def fake_code(user, code, purpose="signin"):
        sent["codes"].append((user.email, code, purpose))

    async def fake_reset(user, link, sent_by):
        sent["links"].append((user.email, link, sent_by))

    async def fake_changed(user, when):
        sent["changed"].append(user.email)

    monkeypatch.setattr(routes.auth.auth, "send_otp_email", fake_code)
    monkeypatch.setattr(routes.auth.password, "send_otp_email", fake_code)
    monkeypatch.setattr(routes.auth.password, "send_password_changed_email", fake_changed)
    monkeypatch.setattr(routes.org.users, "send_reset_email", fake_reset)
    return sent


@pytest.fixture
def passwords():
    for user_id in (RIYA, MEERA, DEV, OLGA, INA):
        set_password(user_id)


def last_code(outbox, purpose):
    return [code for _, code, p in outbox["codes"] if p == purpose][-1]


# ---------- Sign in with a password ----------
def test_a_member_signs_in_with_just_a_password(outbox, passwords):
    browser = api()
    response = browser.post("/auth/login", json={"email": "Dev@SnipTest.in", "password": PASSWORD})
    assert response.status_code == 200, response.text
    assert response.json()["session"]["signed_in_with"] == "password" and outbox["codes"] == []

    cookies = response.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith("snip_session=")).lower()
    csrf_cookie = next(c for c in cookies if c.startswith("snip_csrf=")).lower()
    assert "httponly" in session_cookie and "samesite=lax" in session_cookie and "path=/" in session_cookie
    assert "httponly" not in csrf_cookie  # the page must read this one to send it back
    assert "access_token" not in response.text  # nothing secret in the body

    secret = browser.cookies["snip_session"]
    assert one("SELECT token_hash FROM sessions WHERE user_id = 3") == sha256(secret)  # only the hash is stored
    assert browser.get("/auth/me").json()["user"]["email"] == "dev@sniptest.in"


def test_an_admin_needs_the_password_and_then_a_code(outbox, passwords):
    browser = api()
    first = browser.post("/auth/login", json={"email": "riya@sniptest.in", "password": PASSWORD})
    assert first.status_code == 200 and first.json()["otp_required"] is True
    assert "snip_session" not in first.headers.get("set-cookie", "")  # not signed in yet
    code = last_code(outbox, "second_step")
    done = browser.post("/auth/login/verify", json={"email": "riya@sniptest.in", "otp": code})
    assert done.status_code == 200 and done.json()["session"]["signed_in_with"] == "password+code"
    assert browser.get("/auth/me").status_code == 200


@pytest.mark.parametrize("email, password", [
    ("dev@sniptest.in", "Wrong-Ladder-42"),        # wrong password
    ("nobody@sniptest.in", PASSWORD),             # no such account
    ("ina@sniptest.in", PASSWORD),                # invited, not active
])
def test_every_failed_password_sign_in_looks_the_same(outbox, passwords, email, password):
    response = api().post("/auth/login", json={"email": email, "password": password})
    assert response.status_code == 401
    assert response.json() == {"status_code": 401, "error": "INVALID_CREDENTIALS", "message": "Email or password is incorrect."}


# ---------- Sign in with just a code ----------
def test_a_member_signs_in_with_an_emailed_code(outbox):
    asked = api().post("/auth/code", json={"email": "dev@sniptest.in"})
    assert asked.status_code == 200
    (to, code, purpose), = outbox["codes"]
    assert (to, purpose) == ("dev@sniptest.in", "signin")
    browser = api()
    done = browser.post("/auth/code/verify", json={"email": "dev@sniptest.in", "otp": code})
    assert done.status_code == 200 and done.json()["session"]["signed_in_with"] == "code"


@pytest.mark.parametrize("email", ["riya@sniptest.in", "nobody@sniptest.in", "ina@sniptest.in"])
def test_asking_for_a_code_always_gets_the_same_answer_but_admins_and_strangers_get_no_code(outbox, email):
    member = api().post("/auth/code", json={"email": "meera@sniptest.in"}).json()
    other = api().post("/auth/code", json={"email": email}).json()
    assert other == member
    assert [to for to, _, _ in outbox["codes"]] == ["meera@sniptest.in"]


def test_an_admin_cant_sign_in_with_a_code_alone(outbox):
    put_login_code(RIYA, purpose="signin")  # even if a signin code somehow existed
    response = api().post("/auth/code/verify", json={"email": "riya@sniptest.in", "otp": "123456"})
    assert response.status_code == 400 and response.json()["error"] == "CODE_INVALID"


# ---------- Codes: purpose, lifetime, tries ----------
@pytest.mark.parametrize("made_for, used_at", [
    ("second_step", "/auth/code/verify"),     # an admin's second-step code can't skip the password elsewhere
    ("signin", "/auth/login/verify"),
    ("reset", "/auth/code/verify"),           # a password-reset code doesn't sign anyone in
    ("reset", "/auth/login/verify"),
    ("google_step", "/auth/login/verify"),    # a Google step code only works with step=google
])
def test_a_code_only_works_for_its_own_purpose(made_for, used_at):
    put_login_code(DEV, purpose=made_for)
    response = api().post(used_at, json={"email": "dev@sniptest.in", "otp": "123456"})
    assert response.status_code == 400 and response.json()["error"] == "CODE_INVALID"
    assert one("SELECT count(*) FROM sessions") == 0


def test_codes_last_10_minutes(outbox):
    api().post("/auth/code", json={"email": "dev@sniptest.in"})
    minutes = one("SELECT extract(epoch FROM expires_at - created_at) / 60 FROM login_otps WHERE user_id = 3")
    assert config.OTP_MINUTES == 10 and round(float(minutes)) == 10
    sql("UPDATE login_otps SET expires_at = now() - interval '1 second'")
    late = api().post("/auth/code/verify", json={"email": "dev@sniptest.in", "otp": outbox["codes"][0][1]})
    assert late.status_code == 400 and late.json()["error"] == "CODE_INVALID"


def test_five_wrong_codes_lock_it(outbox):
    api().post("/auth/code", json={"email": "dev@sniptest.in"})
    code = outbox["codes"][0][1]
    wrong = "000000" if code != "000000" else "111111"
    statuses = [api().post("/auth/code/verify", json={"email": "dev@sniptest.in", "otp": wrong}).status_code for _ in range(5)]
    assert statuses == [400, 400, 400, 400, 429]
    assert api().post("/auth/code/verify", json={"email": "dev@sniptest.in", "otp": code}).status_code == 400


# ---------- CSRF ----------
def test_changes_need_the_csrf_header_made_for_this_session(outbox):
    secret = new_session(RIYA)
    cookie = {"Cookie": f"snip_session={secret}"}
    url = f"/users/{DEV}/reset-link"
    assert api().post(url, headers=cookie).json()["error"] == "CSRF_FAILED"  # no header
    assert api().post(url, headers={**cookie, "X-CSRF-Token": "x" * 64}).json()["error"] == "CSRF_FAILED"  # made up
    someone_elses = csrf_for(new_session(MEERA))
    assert api().post(url, headers={**cookie, "X-CSRF-Token": someone_elses}).json()["error"] == "CSRF_FAILED"
    assert outbox["links"] == []
    assert api().get("/auth/me", headers=cookie).status_code == 200  # reading needs no header
    assert api().post(url, headers={**cookie, "X-CSRF-Token": csrf_for(secret)}).status_code == 200


# ---------- When sessions end ----------
@pytest.mark.parametrize("columns", [
    {"expires_at": "now() - interval '1 second'"},          # past its hard end (SESSION_HOURS)
    {"last_seen_at": "now() - interval '31 minutes'"},      # idle too long (SESSION_IDLE_MINUTES)
])
def test_ended_sessions_dont_work_and_are_deleted(columns):
    secret = new_session(DEV, **columns)
    response = api().get("/auth/me", headers={"Cookie": f"snip_session={secret}"})
    assert response.status_code == 401 and response.json()["error"] == "SESSION_ENDED"
    assert one("SELECT count(*) FROM sessions") == 0


def test_using_a_session_keeps_it_alive_but_never_past_its_hard_end():
    secret = new_session(DEV, last_seen_at="now() - interval '20 minutes'")
    assert api().get("/auth/me", headers={"Cookie": f"snip_session={secret}"}).status_code == 200
    assert one("SELECT now() - last_seen_at < interval '1 minute' FROM sessions") is True
    hard_end_before = one("SELECT expires_at FROM sessions")
    api().get("/auth/me", headers={"Cookie": f"snip_session={secret}"})
    assert one("SELECT expires_at FROM sessions") == hard_end_before


def test_no_cookie_means_not_signed_in():
    response = api().get("/auth/me")
    assert response.status_code == 401 and response.json()["error"] == "SESSION_MISSING"


def test_sign_out_ends_only_this_browser():
    laptop, phone = signed_in("dev@sniptest.in"), signed_in("dev@sniptest.in")
    response = laptop.post("/auth/logout")
    assert response.status_code == 200 and 'snip_session=""' in response.headers.get("set-cookie", "")
    assert laptop.get("/auth/me").status_code == 401
    assert phone.get("/auth/me").status_code == 200


def test_sign_out_everywhere_ends_every_browser():
    laptop, phone = signed_in("dev@sniptest.in"), signed_in("dev@sniptest.in")
    meera = signed_in("meera@sniptest.in")
    assert laptop.post("/auth/logout-everywhere").status_code == 200
    assert laptop.get("/auth/me").status_code == 401 and phone.get("/auth/me").status_code == 401
    assert meera.get("/auth/me").status_code == 200  # other people stay signed in


# ---------- Forgot password, by code ----------
def test_forgot_password_by_code_changes_it_and_signs_out_everywhere(outbox, passwords):
    phone = signed_in("dev@sniptest.in")
    asked = api().post("/auth/forgot-password", json={"email": "dev@sniptest.in"})
    assert asked.status_code == 200
    code = last_code(outbox, "reset")
    new = "Walrus-Harbour-Lamp-9"
    done = api().post("/auth/forgot-password/reset",
                      json={"email": "dev@sniptest.in", "otp": code, "new_password": new, "confirm_password": new})
    assert done.status_code == 200, done.text
    assert phone.get("/auth/me").status_code == 401  # signed out everywhere
    assert outbox["changed"] == ["dev@sniptest.in"]
    assert api().post("/auth/login", json={"email": "dev@sniptest.in", "password": PASSWORD}).status_code == 401
    assert api().post("/auth/login", json={"email": "dev@sniptest.in", "password": new}).status_code == 200


@pytest.mark.parametrize("email", ["nobody@sniptest.in", "ina@sniptest.in"])
def test_forgot_password_answers_the_same_for_everyone(outbox, email):
    real = api().post("/auth/forgot-password", json={"email": "dev@sniptest.in"}).json()
    assert api().post("/auth/forgot-password", json={"email": email}).json() == real
    assert [to for to, _, _ in outbox["codes"]] == ["dev@sniptest.in"]


@pytest.mark.parametrize("new, error", [
    ("Short-1", "VALIDATION_ERROR"),
    ("qwerty@123456", "VALIDATION_ERROR"),       # common, with extras
    ("123456789012", "VALIDATION_ERROR"),        # a run
    ("dev-mehta-rocks-2026", "PASSWORD_TOO_PERSONAL"),
    ("sniptest-forever-42", "PASSWORD_TOO_PERSONAL"),  # the company's domain
])
def test_weak_new_passwords_are_refused_and_dont_use_up_the_code(outbox, new, error):
    put_login_code(DEV, purpose="reset")
    response = api().post("/auth/forgot-password/reset",
                          json={"email": "dev@sniptest.in", "otp": "123456", "new_password": new, "confirm_password": new})
    assert response.status_code == 400 and response.json()["error"] == error
    if error == "VALIDATION_ERROR":  # rejected before the code is even looked at
        assert one("SELECT count(*) FROM login_otps WHERE purpose = 'reset'") == 1


# ---------- An admin's reset link ----------
def test_an_admin_sends_a_30_minute_reset_link(outbox, passwords):
    dev_phone = signed_in("dev@sniptest.in")
    response = api().post(f"/users/{DEV}/reset-link", headers=as_user(RIYA))
    assert response.status_code == 200, response.text
    (to, link, sent_by), = outbox["links"]
    assert (to, sent_by) == ("dev@sniptest.in", "Riya Kapoor")
    minutes = one("SELECT extract(epoch FROM expires_at - created_at) / 60 FROM magic_links WHERE user_id = 3 AND purpose = 'reset'")
    assert round(float(minutes)) == 30
    assert api().post("/auth/login", json={"email": "dev@sniptest.in", "password": PASSWORD}).status_code == 200  # old one still works

    token = parse_qs(urlsplit(link).query)["token"][0]
    new = "Walrus-Harbour-Lamp-9"
    done = api().post("/auth/reset-password", json={"token": token, "new_password": new, "confirm_password": new})
    assert done.status_code == 200, done.text
    assert dev_phone.get("/auth/me").status_code == 401  # every session ended
    again = api().post("/auth/reset-password", json={"token": token, "new_password": new + "x", "confirm_password": new + "x"})
    assert (again.status_code, again.json()["error"]) == (410, "RESET_LINK_USED")  # the link works once, and says so


@pytest.mark.parametrize("admin, target, status", [
    (OLGA, DEV, 404),     # someone in another company
    (RIYA, RIYA, 400),    # yourself: use Forgot password
    (RIYA, INA, 409),     # not activated (WRONG_STATUS): resend the invite instead
    (MEERA, DEV, 403),    # not an admin
])
def test_reset_links_only_for_active_people_in_your_own_company(outbox, admin, target, status):
    assert api().post(f"/users/{target}/reset-link", headers=as_user(admin)).status_code == status
    assert outbox["links"] == []


# ---------- Worker clean-up ----------
def test_cleanup_removes_ended_sessions_and_expired_codes():
    live = new_session(DEV)
    new_session(DEV, expires_at="now() - interval '1 minute'")
    new_session(MEERA, last_seen_at="now() - interval '2 hours'")
    put_login_code(DEV, purpose="signin")
    put_login_code(MEERA, purpose="reset")
    sql("UPDATE login_otps SET expires_at = now() - interval '1 second' WHERE user_id = 2")
    counts = asyncio.run(remove_expired())
    assert counts["sessions"] == 2 and counts["codes"] == 1
    assert one("SELECT token_hash FROM sessions") == sha256(live)
    assert one("SELECT count(*) FROM login_otps") == 1


# ---------- Migration 0008 ----------
def alembic(*args):
    done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=os.environ, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_migration_0008_down_and_up():
    try:
        alembic("downgrade", "0007")
        tables = {r[0] for r in sql("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
        assert "sessions" not in tables
    finally:
        alembic("upgrade", "head")
    with pytest.raises(Exception):  # the database refuses a purpose it doesn't know
        sql("INSERT INTO login_otps(user_id, company_id, purpose, code_hash, attempts, created_at, expires_at) "
            "VALUES (3, 1, 'anything', 'x', 0, now(), now())")
    with pytest.raises(Exception):  # and a token "hash" that isn't one
        sql("INSERT INTO sessions(user_id, company_id, token_hash, signed_in_with, expires_at) VALUES (3, 1, 'plain-secret', 'password', now())")
