"""Phase 2: one work email per account.

    sign-up       company from the work email's domain, free providers refused, a taken domain says
                  "ask your admin", an emailed code activates the admin, abandoned sign-ups free the domain
    invites       only to the company's own domain; the invited email is what they sign in with
    passwords     hashed (bcrypt), never stored as typed; codes stored as hashes
    migration     0007 carries people over and back
    frontend      the free-email list in rules.ts matches the backend's

No email leaves the tests: the send functions are swapped for ones that remember what they'd have sent.
"""

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import routes.org.invites
import routes.auth.signup
from helpers import api, as_user, one, sql
from middleware.errors import AppError
from services.org.public_domains import PUBLIC_EMAIL_DOMAINS

ROOT = Path(__file__).resolve().parents[2]
GOOD = {"company_name": "Acme Retail", "full_name": "Priya Raman", "email": "Priya@Acme.in",
        "password": "Tangerine-Ladder-42", "confirm_password": "Tangerine-Ladder-42"}


@pytest.fixture
def outbox(monkeypatch):
    """Catches the sign-up codes and invite links instead of emailing them."""
    sent = {"codes": [], "links": []}

    async def fake_code(user, code, purpose="signin"):
        sent["codes"].append((user.email, code, purpose))

    async def fake_invite(user, link, invited_by, hours, note=None):
        sent["links"].append((user.email, link))

    monkeypatch.setattr(routes.auth.signup, "send_otp_email", fake_code)
    monkeypatch.setattr(routes.org.invites, "send_invite_email", fake_invite)
    return sent


def signup(**changes):
    return api().post("/auth/signup", json={**GOOD, **changes})


# ---------- Sign-up ----------
def test_signup_creates_the_company_from_the_email_domain_and_waits_for_the_code(outbox):
    response = signup()
    assert response.status_code == 202, response.text
    assert "p***@acme.in" in response.json()["message"]

    company = sql("SELECT name, domain FROM companies WHERE domain = 'acme.in'")
    assert [tuple(r) for r in company] == [("Acme Retail", "acme.in")]
    email, active, role, password_hash = sql(
        "SELECT u.email, u.is_active, r.name, u.password_hash FROM users u JOIN roles r ON r.id = u.role_id "
        "JOIN companies c ON c.id = u.company_id WHERE c.domain = 'acme.in'")[0]
    assert (email, active, role) == ("priya@acme.in", False, "admin")  # stored lowercase, inactive until the code
    assert password_hash.startswith("$2b$") and "Tangerine-Ladder-42" not in password_hash  # bcrypt, never the password
    (to, code, purpose), = outbox["codes"]
    assert (to, purpose) == ("priya@acme.in", "signup") and re.fullmatch(r"\d{6}", code)
    stored, purpose = sql("SELECT code_hash, purpose FROM login_otps o JOIN users u ON u.id = o.user_id WHERE u.email = 'priya@acme.in'")[0]
    assert code not in stored and purpose == "signup"  # only a hash of the code is kept, tied to its purpose


def test_the_right_code_activates_the_admin_and_signs_them_in(outbox):
    signup()
    code = outbox["codes"][0][1]
    browser = api()
    response = browser.post("/auth/signup/verify", json={"email": "priya@acme.in", "otp": code})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["email"] == "priya@acme.in" and body["user"]["role"] == "admin" and body["user"]["is_active"]
    assert body["session"]["signed_in_with"] == "signup" and "access_token" not in body
    me = browser.get("/auth/me")  # the session cookie is all it needs
    assert me.json()["user"]["company"] == "Acme Retail"
    # The code works once.
    again = api().post("/auth/signup/verify", json={"email": "priya@acme.in", "otp": code})
    assert again.status_code == 400


def test_a_wrong_code_counts_and_five_lock_it(outbox):
    signup()
    code = outbox["codes"][0][1]
    wrong = "000000" if code != "000000" else "111111"
    statuses = [api().post("/auth/signup/verify", json={"email": "priya@acme.in", "otp": wrong}).status_code for _ in range(5)]
    assert statuses == [400, 400, 400, 400, 429]  # CODE_INVALID four times, then CODE_LOCKED
    # After the lock even the right code is refused, and the admin stays inactive.
    assert api().post("/auth/signup/verify", json={"email": "priya@acme.in", "otp": code}).status_code == 400
    assert one("SELECT is_active FROM users WHERE email = 'priya@acme.in'") is False


@pytest.mark.parametrize("email", ["priya@gmail.com", "priya@Outlook.com", "priya@yahoo.co.in", "priya@rediffmail.com"])
def test_free_email_providers_cant_start_a_company(outbox, email):
    response = signup(email=email)
    assert response.status_code == 400
    assert response.json()["message"].startswith("email: use your work email")
    assert outbox["codes"] == [] and one("SELECT count(*) FROM companies") == 2


def test_a_domain_with_a_company_is_told_to_ask_its_admin(outbox):
    response = signup(email="newbie@sniptest.in", company_name="Another Name")
    assert response.status_code == 409
    assert response.json()["error"] == "DOMAIN_TAKEN"
    assert "Ask your admin" in response.json()["message"]
    assert outbox["codes"] == []


def test_an_unconfirmed_signup_holds_the_domain_until_its_code_expires(outbox):
    signup()
    assert signup(email="attacker@acme.in", full_name="Someone Else").status_code == 409  # code still live
    sql("UPDATE login_otps SET expires_at = now() - interval '1 minute'")  # the code runs out
    response = signup(email="real.owner@acme.in", full_name="Real Owner")
    assert response.status_code == 202
    assert [r[0] for r in sql("SELECT email FROM users u JOIN companies c ON c.id = u.company_id WHERE c.domain = 'acme.in'")] == ["real.owner@acme.in"]


def test_signup_verify_cant_activate_an_invited_person(outbox):
    # Ina (sniptest.in) was invited and never activated: the sign-up route must not let anyone activate her.
    response = api().post("/auth/signup/verify", json={"email": "ina@sniptest.in", "otp": "123456"})
    assert response.status_code == 400 and response.json()["error"] == "CODE_INVALID"  # same as a wrong code
    assert one("SELECT is_active FROM users WHERE email = 'ina@sniptest.in'") is False


def test_nothing_is_saved_if_the_code_email_fails(monkeypatch):
    async def mail_down(*args, **kwargs):
        raise AppError(503, "EMAIL_NOT_SENT", "We couldn't send the email.")

    monkeypatch.setattr(routes.auth.signup, "send_otp_email", mail_down)
    assert signup().status_code == 503
    assert one("SELECT count(*) FROM companies WHERE domain = 'acme.in'") == 0
    assert one("SELECT count(*) FROM users WHERE email = 'priya@acme.in'") == 0


@pytest.mark.parametrize("changes", [
    {"confirm_password": "Different-Ladder-42"},
    {"password": "short", "confirm_password": "short"},
    {"password": "Password123456!", "confirm_password": "Password123456!"},  # common, dressed up
    {"password": "priya-is-the-boss", "confirm_password": "priya-is-the-boss"},  # contains her name
    {"password": "AcmeRetail2026!", "confirm_password": "AcmeRetail2026!"},  # contains the company
])
def test_passwords_must_match_and_be_strong(outbox, changes):
    assert signup(**changes).status_code == 400
    assert one("SELECT count(*) FROM companies WHERE domain = 'acme.in'") == 0


def test_resend_gives_a_new_code_and_the_old_one_dies(outbox):
    signup()
    old = outbox["codes"][0][1]
    sql("UPDATE login_otps SET created_at = now() - interval '2 minutes'")  # past the 60-second cooldown
    assert api().post("/auth/signup/resend", json={"email": "priya@acme.in"}).status_code == 200
    new = outbox["codes"][1][1]
    if new != old:
        assert api().post("/auth/signup/verify", json={"email": "priya@acme.in", "otp": old}).status_code == 400
    assert api().post("/auth/signup/verify", json={"email": "priya@acme.in", "otp": new}).status_code == 200


def test_the_old_register_route_is_gone():
    assert api().post("/companies/register", json={}).status_code in (404, 405)


# ---------- Invites ----------
def invite(email, role="member"):
    return api().post("/invites", headers=as_user(1), json={"full_name": "Kiran Das", "email": email, "role": role})


@pytest.mark.parametrize("email", ["kiran@gmail.com", "kiran@otherco.in", "kiran@sniptest.in.evil.com", "kiran@mail.sniptest.in"])
def test_invites_only_go_to_the_companys_own_domain(outbox, email):
    response = invite(email)
    assert response.status_code == 400 and response.json()["error"] == "WRONG_DOMAIN"
    assert outbox["links"] == []


def test_an_email_that_already_has_an_account_cant_be_invited(outbox):
    response = invite("Meera@SnipTest.in")
    assert response.status_code == 409 and response.json()["error"] == "EMAIL_TAKEN"


def test_an_invited_person_activates_and_signs_in_with_the_invited_email(outbox):
    assert invite("kiran@sniptest.in").status_code == 201
    (to, link), = outbox["links"]
    assert to == "kiran@sniptest.in"
    token = parse_qs(urlsplit(link).query)["token"][0]

    info = api().get("/auth/link", params={"token": token, "purpose": "invite"}).json()
    assert info["email"] == "kiran@sniptest.in" and info["invited_by"] == "Riya Kapoor"
    done = api().post("/auth/activate", json={"token": token, "password": "Tangerine-Ladder-42", "confirm_password": "Tangerine-Ladder-42"})
    assert done.status_code == 200 and done.json()["email"] == "kiran@sniptest.in"
    assert done.json()["session"]["signed_in_with"] == "invite" and "snip_session" in done.cookies  # signed in at once (FR-I5)

    # A member signs in with that same email and their password alone.
    login = api().post("/auth/login", json={"email": "kiran@sniptest.in", "password": "Tangerine-Ladder-42"})
    assert login.status_code == 200 and login.json()["user"]["email"] == "kiran@sniptest.in"
    wrong = api().post("/auth/login", json={"email": "kiran@sniptest.in", "password": "Wrong-Ladder-42"})
    assert wrong.status_code == 401


# ---------- Migration 0007 ----------
def alembic(*args):
    done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=os.environ, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_migration_0007_carries_people_over_and_drops_outside_invites():
    try:
        alembic("downgrade", "0006")
        cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns WHERE table_name = 'users'")}
        assert {"username", "personal_email", "company_email"} <= cols and "email" not in cols
        # Old shape: an unactivated invite to a gmail address, and one to an address on the domain.
        sql("INSERT INTO users(company_id, role_id, full_name, username, personal_email, is_active) VALUES "
            "(1, 4, 'Outside Invite', 'outside_x', 'outside@gmail.com', false), "
            "(1, 4, 'Inside Invite', 'inside_x', 'Inside@Sniptest.in', false)")
    finally:
        alembic("upgrade", "head")
    emails = {r[0] for r in sql("SELECT email FROM users")}
    assert {"riya@sniptest.in", "meera@sniptest.in", "olga@otherco.in", "inside@sniptest.in"} <= emails
    assert "outside@gmail.com" not in emails
    with pytest.raises(Exception):  # the database itself refuses an uppercase email
        sql("INSERT INTO users(company_id, role_id, full_name, email) VALUES (1, 4, 'X', 'Upper@sniptest.in')")


def test_frontend_free_email_list_matches_the_backend():
    source = (ROOT / "frontend/src/lib/rules.ts").read_text()
    block = re.search(r"PUBLIC_EMAIL_DOMAINS: readonly string\[\] = \[(.*?)\];", source, re.S).group(1)
    assert set(re.findall(r'"([^"]+)"', block)) == set(PUBLIC_EMAIL_DOMAINS)
