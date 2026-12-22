"""Phase 4: the admin console's Users page (PRD v1.1 FR-I1 to FR-I8, FR-A5).

The seeded people (tests/helpers.py): 1 Riya (admin), 2 Meera (coordinator), 3 Dev (member),
4 Olga (admin of Other Co), 5 Ina (invited, not active yet, no link).
"""

from urllib.parse import parse_qs, urlsplit

import pytest

import routes.org.invites
import routes.org.users
from helpers import PASSWORD, api, as_user, one, set_password, signed_in, sql

RIYA, MEERA, DEV, OLGA, INA = 1, 2, 3, 4, 5


@pytest.fixture
def outbox(monkeypatch):
    """Catches invite and reset emails instead of sending them."""
    sent = []

    async def fake_invite(user, link, invited_by, hours, note=None):
        sent.append({"to": user.email, "link": link, "by": invited_by, "hours": hours, "note": note})

    async def fake_reset(user, link, sent_by):
        sent.append({"to": user.email, "link": link, "by": sent_by})

    monkeypatch.setattr(routes.org.invites, "send_invite_email", fake_invite)
    monkeypatch.setattr(routes.org.users, "send_invite_email", fake_invite)
    monkeypatch.setattr(routes.org.users, "send_reset_email", fake_reset)
    return sent


def token_of(mail: dict) -> str:
    return parse_qs(urlsplit(mail["link"]).query)["token"][0]


def statuses(admin: int = RIYA) -> dict:
    return {u["email"]: u["status"] for u in api().get("/users", headers=as_user(admin)).json()["users"]}


def invite(email="kiran@sniptest.in", **extra):
    body = {"full_name": "Kiran Das", "email": email, "role": "member", **extra}
    return api().post("/invites", headers=as_user(RIYA), json=body)


def act(action: str, user_id: int, admin: int = RIYA, **body):
    return api().post(f"/users/{user_id}/{action}", headers=as_user(admin), json=body)


def no_waiting():
    """Lets a resend happen now: moves every link's creation back past the 60-second cooldown."""
    sql("UPDATE magic_links SET created_at = created_at - interval '2 minutes'")


# ---------- Inviting (FR-I1, FR-I2) ----------


@pytest.mark.parametrize("hours", [24, 48, 168])
def test_the_admin_picks_how_long_the_invite_link_works(outbox, hours):
    assert invite(expires_hours=hours).status_code == 201
    assert outbox[0]["hours"] == hours
    lifetime = one("SELECT extract(epoch FROM expires_at - created_at) / 3600 FROM magic_links WHERE purpose = 'invite'")
    assert round(float(lifetime)) == hours


def test_other_lifetimes_and_long_notes_are_refused(outbox):
    assert invite(expires_hours=72).status_code == 400
    assert invite(note="x" * 301).status_code == 400
    assert outbox == []


def test_the_note_is_saved_and_sent(outbox):
    assert invite(note="  Welcome aboard!  ").status_code == 201
    assert outbox[0]["note"] == "Welcome aboard!"
    assert one("SELECT note FROM magic_links") == "Welcome aboard!"


def test_the_preview_shows_the_email_with_the_note_escaped(outbox):
    response = api().post("/invites/preview", headers=as_user(RIYA),
                          json={"full_name": "Kiran", "role": "viewer", "expires_hours": 168, "note": "<script>alert(1)</script>"})
    assert response.status_code == 200
    body = response.json()
    assert body["subject"] == "Riya Kapoor invited you to Snip Test Co on Snip"
    assert "<script>" not in body["html"] and "&lt;script&gt;" in body["html"]
    assert "7 days" in body["html"] and "viewer" in body["html"] and "Chennai" in body["html"]
    assert outbox == [] and one("SELECT count(*) FROM magic_links") == 0  # nothing sent, nothing saved


def test_only_admins_can_preview(outbox):
    assert api().post("/invites/preview", headers=as_user(MEERA), json={}).status_code == 403


# ---------- Activation signs you in (FR-I5) ----------


def test_activating_signs_you_in_and_the_link_then_says_already_used(outbox):
    invite()
    token = token_of(outbox[0])
    info = api().get("/auth/link", params={"token": token, "purpose": "invite"}).json()
    assert info["email_verified"] is True and info["invited_by"] == "Riya Kapoor"

    browser = api()
    done = browser.post("/auth/activate", json={"token": token, "password": PASSWORD, "confirm_password": PASSWORD})
    assert done.status_code == 200, done.text
    assert done.json()["session"]["signed_in_with"] == "invite"
    me = browser.get("/auth/me")
    assert me.status_code == 200 and me.json()["user"]["email"] == "kiran@sniptest.in"
    assert one("SELECT last_sign_in_at IS NOT NULL FROM users WHERE email = 'kiran@sniptest.in'")

    again = api().get("/auth/link", params={"token": token, "purpose": "invite"})
    assert (again.status_code, again.json()["error"]) == (410, "INVITE_LINK_USED")
    page = api().get("/auth/activate", params={"token": token})
    assert page.status_code == 410 and "already used" in page.text


# ---------- Statuses ----------


def test_the_list_shows_every_status(outbox):
    invite("sent@sniptest.in")
    invite("gone@sniptest.in")
    invite("late@sniptest.in")
    sql("UPDATE magic_links SET expires_at = now() - interval '1 minute' WHERE user_id = (SELECT id FROM users WHERE email = 'late@sniptest.in')")
    gone = one("SELECT id FROM users WHERE email = 'gone@sniptest.in'")
    assert act("revoke", gone).status_code == 200
    assert act("disable", DEV, reason="Left the company").status_code == 200

    seen = statuses()
    assert seen["riya@sniptest.in"] == "active"
    assert seen["sent@sniptest.in"] == "invite_sent"
    assert seen["late@sniptest.in"] == "invite_expired"
    assert seen["ina@sniptest.in"] == "invite_expired"  # invited before links were kept: no link at all
    assert seen["gone@sniptest.in"] == "invite_revoked"
    assert seen["dev@sniptest.in"] == "disabled"
    assert "olga@otherco.in" not in seen  # another company

    dev = next(u for u in api().get("/users", headers=as_user(RIYA)).json()["users"] if u["id"] == DEV)
    assert (dev["disabled_by"], dev["disabled_reason"]) == ("Riya Kapoor", "Left the company")


# ---------- Resend (FR-I3) ----------


def test_resend_keeps_the_expiry_and_note_and_kills_the_old_link(outbox):
    invite(expires_hours=168, note="Hello")
    old = token_of(outbox[0])
    kiran = one("SELECT id FROM users WHERE email = 'kiran@sniptest.in'")
    assert act("resend", kiran).json()["error"] == "INVITE_RESEND_TOO_SOON"
    no_waiting()

    response = act("resend", kiran)
    assert response.status_code == 200, response.text
    assert (outbox[1]["hours"], outbox[1]["note"]) == (168, "Hello")
    gone = api().get("/auth/link", params={"token": old, "purpose": "invite"})
    assert (gone.status_code, gone.json()["error"]) == (400, "INVITE_LINK_INVALID")  # replaced
    assert api().get("/auth/link", params={"token": token_of(outbox[1]), "purpose": "invite"}).status_code == 200


def test_at_most_five_resends_a_day(outbox):
    invite()
    kiran = one("SELECT id FROM users WHERE email = 'kiran@sniptest.in'")
    for _ in range(5):
        no_waiting()
        assert act("resend", kiran).status_code == 200
    no_waiting()
    sixth = act("resend", kiran)
    assert (sixth.status_code, sixth.json()["error"]) == (429, "INVITE_RESEND_LIMIT")
    assert len(outbox) == 6  # the invite and five resends

    sql("UPDATE magic_links SET resends_since = now() - interval '25 hours'")  # a day later
    no_waiting()
    assert act("resend", kiran).status_code == 200


def test_an_old_invite_without_a_link_can_be_resent(outbox):
    assert act("resend", INA).status_code == 200
    assert outbox[0]["to"] == "ina@sniptest.in" and outbox[0]["by"] == "Riya Kapoor"


# ---------- Revoke and invite again (FR-I4) ----------


def test_a_revoked_link_stops_working_at_once_and_says_so(outbox):
    invite()
    token = token_of(outbox[0])
    kiran = one("SELECT id FROM users WHERE email = 'kiran@sniptest.in'")
    assert act("revoke", kiran).status_code == 200

    tried = api().post("/auth/activate", json={"token": token, "password": PASSWORD, "confirm_password": PASSWORD})
    assert (tried.status_code, tried.json()["error"]) == (410, "INVITE_LINK_REVOKED")
    assert act("resend", kiran).json()["error"] == "WRONG_STATUS"  # revoked: "Invite again" instead

    again = act("invite-again", kiran, expires_hours=24)
    assert again.status_code == 200
    done = api().post("/auth/activate", json={"token": token_of(outbox[1]), "password": PASSWORD, "confirm_password": PASSWORD})
    assert done.status_code == 200


def test_an_expired_link_says_it_expired(outbox):
    invite()
    sql("UPDATE magic_links SET expires_at = now() - interval '1 second'")
    tried = api().get("/auth/link", params={"token": token_of(outbox[0]), "purpose": "invite"})
    assert (tried.status_code, tried.json()["error"]) == (410, "INVITE_LINK_EXPIRED")


# ---------- Disable and enable (FR-A5) ----------


def test_disabling_ends_every_session_and_blocks_every_way_in(outbox):
    set_password(DEV)
    phone = signed_in("dev@sniptest.in")
    assert phone.get("/auth/me").status_code == 200

    assert act("disable", DEV, reason="Left").status_code == 200
    assert phone.get("/auth/me").status_code == 401  # signed out at once
    assert one("SELECT count(*) FROM sessions WHERE user_id = 3") == 0

    right = api().post("/auth/login", json={"email": "dev@sniptest.in", "password": PASSWORD})
    assert (right.status_code, right.json()["error"]) == (403, "ACCOUNT_DISABLED")  # the password proves it's them
    wrong = api().post("/auth/login", json={"email": "dev@sniptest.in", "password": "Wrong-Ladder-42"})
    assert (wrong.status_code, wrong.json()["error"]) == (401, "INVALID_CREDENTIALS")  # strangers learn nothing
    api().post("/auth/code", json={"email": "dev@sniptest.in"})
    assert one("SELECT count(*) FROM login_otps WHERE user_id = 3") == 0  # no sign-in code is sent
    api().post("/auth/forgot-password", json={"email": "dev@sniptest.in"})
    assert one("SELECT count(*) FROM login_otps WHERE user_id = 3") == 0  # nor a reset code
    assert act("reset-link", DEV).json()["error"] == "WRONG_STATUS"

    assert one("SELECT count(*) FROM users WHERE id = 3") == 1  # nothing deleted
    with pytest.raises(Exception):  # the database refuses "disabled but active"
        sql("UPDATE users SET is_active = true WHERE id = 3")


def test_a_reset_link_sent_before_disabling_stops_working(outbox):
    set_password(DEV)
    assert act("reset-link", DEV).status_code == 200
    token = token_of(outbox[0])
    assert act("disable", DEV).status_code == 200
    tried = api().post("/auth/reset-password", json={"token": token, "new_password": "Walrus-Harbour-Lamp-9", "confirm_password": "Walrus-Harbour-Lamp-9"})
    assert tried.status_code == 410


def test_enable_lets_them_sign_in_again_with_the_same_role(outbox):
    set_password(DEV)
    act("disable", DEV)
    assert act("enable", DEV).status_code == 200
    login = api().post("/auth/login", json={"email": "dev@sniptest.in", "password": PASSWORD})
    assert login.status_code == 200 and login.json()["user"]["role"] == "member"
    assert one("SELECT disabled_at IS NULL AND disabled_reason IS NULL FROM users WHERE id = 3")


@pytest.mark.parametrize("admin, target, action, status", [
    (RIYA, RIYA, "disable", 400),   # yourself
    (RIYA, INA, "disable", 409),    # not active yet: revoke the invite instead
    (RIYA, DEV, "enable", 409),     # not disabled
    (RIYA, OLGA, "disable", 404),   # another company
    (MEERA, DEV, "disable", 403),   # coordinators can't
    (RIYA, DEV, "revoke", 409),     # active: nothing to revoke
])
def test_actions_only_where_they_make_sense(outbox, admin, target, action, status):
    assert act(action, target, admin).status_code == status


# ---------- Role ----------


def test_the_admin_changes_a_role_and_it_applies_at_once(outbox):
    dev_session = as_user(DEV)
    assert api().get("/users", headers=dev_session).status_code == 403
    assert act("role", DEV, role="coordinator").status_code == 200
    assert one("SELECT r.name FROM users u JOIN roles r ON r.id = u.role_id WHERE u.id = 3") == "coordinator"


@pytest.mark.parametrize("target, role, status", [(RIYA, "member", 400), (DEV, "admin", 400), (OLGA, "member", 404)])
def test_role_changes_that_are_refused(outbox, target, role, status):
    assert act("role", target, role=role).status_code == status
