"""Phase 10: sharing one link with a Viewer (PRD v1.1 FR-S1–S5, AC7), click stats and CSV (FR-L6), and the
per-link limit alert for coordinators.

The world (on top of tests/helpers.py: 1 Riya admin, 2 Meera coordinator, 3 Dev member, 4 Olga admin of
company 2, 5 Ina invited):
    6 Vik viewer (in Diwali)       7 Leela viewer (in no workspace)   8 Sanya viewer, invite not accepted
    9 Sanjeev viewer, disabled    10 Maya member (in Diwali)          11 Kiran coordinator (in no workspace)
   12 Omar coordinator, company 2  13 Zed viewer, company 2
    workspace 1 "Diwali" (Meera): Dev, Maya members; Vik viewer
        link 1 dev-ig (Dev's)   link 2 maya-sms (Maya's)
    workspace 2 "Newsletter" (Meera): Dev member
        link 3 nl-dec (Meera's) link 4 nl-old (Meera's)
    workspace 3 "Other" (Omar, company 2)
"""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from database.tenant import SYSTEM
from helpers import api, as_app, as_user, one, sql
from services import rate_limit
from services.links.stats import cell

RIYA, MEERA, DEV, OLGA, INA, VIK, LEELA, SANYA, SANJEEV, MAYA, KIRAN, OMAR, ZED = range(1, 14)
DIWALI, NEWSLETTER = 1, 2
DEV_IG, MAYA_SMS, NL_DEC, NL_OLD = 1, 2, 3, 4


@pytest.fixture(autouse=True)
def world(monkeypatch):
    monkeypatch.setattr(rate_limit, "_now", lambda: 1_800_000_000.0)  # a steady limiter minute
    sql("INSERT INTO users(company_id, role_id, full_name, email, is_active, disabled_at) VALUES "
        "(1, 4, 'Vik Rao', 'vik@sniptest.in', true, NULL), (1, 4, 'Leela Menon', 'leela@sniptest.in', true, NULL), "
        "(1, 4, 'Sanya Roy', 'sanya@sniptest.in', false, NULL), (1, 4, 'Sanjeev Tiwari', 'sanjeev@sniptest.in', false, now()), "
        "(1, 3, 'Maya Nair', 'maya@sniptest.in', true, NULL), (1, 2, 'Kiran Iyer', 'kiran@sniptest.in', true, NULL), "
        "(2, 2, 'Omar Ali', 'omar@otherco.in', true, NULL), (2, 4, 'Zed Khan', 'zed@otherco.in', true, NULL)")
    diwali = [{"user_id": DEV, "role": "member"}, {"user_id": MAYA, "role": "member"}, {"user_id": VIK, "role": "viewer"}]
    for body, who in [({"name": "Diwali", "members": diwali}, MEERA),
                      ({"name": "Newsletter", "members": [{"user_id": DEV, "role": "member"}]}, MEERA),
                      ({"name": "Other"}, OMAR)]:
        assert api().post("/workspaces", headers=as_user(who), json=body).status_code == 201
    for who, ws, alias in [(DEV, DIWALI, "dev-ig"), (MAYA, DIWALI, "maya-sms"), (MEERA, NEWSLETTER, "nl-dec"), (MEERA, NEWSLETTER, "nl-old")]:
        made = api().post("/links", headers=as_user(who), json={"workspace_id": ws, "destination": f"https://acme.in/{alias}", "alias": alias})
        assert made.status_code == 201, made.text


def call(method: str, who: int, path: str, **kwargs):
    return api().request(method, path, headers=as_user(who), **kwargs)


def share(who: int, link: int, user: int, **body):
    return call("POST", who, f"/links/{link}/shares", json={"user_id": user, **body})


def error(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


# ---------- Sharing (Option B) ----------


def test_a_viewer_given_one_link_sees_that_link_and_nothing_else_in_its_workspace():
    response = share(MEERA, NL_DEC, LEELA)
    assert response.status_code == 200, response.text
    [given] = response.json()["shares"]
    assert given["user"]["full_name"] == "Leela Menon" and given["shared_by"] == "Meera Shah" and not given["expired"]
    ends = datetime.fromisoformat(given["expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(days=29, hours=23) < ends <= timedelta(days=30)  # FR-S3: 30 days unless chosen otherwise

    seen = call("GET", LEELA, f"/links/{NL_DEC}").json()
    assert (seen["code"], seen["access"], seen["workspace"]["name"]) == ("nl-dec", "share", "Newsletter")
    assert seen["can_edit"] is False and seen["can_share"] is False and seen["history"] == [] and seen["visible_to"] is None
    assert [s["user"]["id"] for s in seen["shares"]] == [LEELA]  # her own share: when it ends
    assert call("GET", LEELA, f"/links/{NL_OLD}").status_code == 404  # the rest of the workspace stays private
    assert call("GET", LEELA, "/links").json()["links"] == []  # the Links pages: only workspaces she's in
    assert call("GET", LEELA, "/workspaces").json()["workspaces"] == []
    assert call("GET", LEELA, f"/workspaces/{NEWSLETTER}").status_code == 404

    [row] = call("GET", LEELA, "/links/shared").json()["shares"]  # FR-S5
    assert (row["link"]["code"], row["link"]["workspace"], row["shared_by"]) == ("nl-dec", "Newsletter", "Meera Shah")
    assert row["expires_at"] == given["expires_at"]


def test_ac7_invited_viewer_422_then_after_accepting_ok_then_after_the_end_date_404():
    assert error(share(MEERA, NL_DEC, SANYA)) == (422, "NOT_ACTIVE_VIEWER")
    sql("UPDATE users SET is_active = true WHERE id = :u", u=SANYA)  # she sets her password
    assert share(MEERA, NL_DEC, SANYA).status_code == 200
    assert call("GET", SANYA, f"/links/{NL_DEC}").status_code == 200

    sql("UPDATE link_shares SET created_at = now() - interval '31 days', expires_at = now() - interval '1 second' WHERE user_id = :u", u=SANYA)
    assert call("GET", SANYA, f"/links/{NL_DEC}").status_code == 404  # no job ran: the end date alone did it
    assert call("GET", SANYA, f"/links/{NL_DEC}/stats").status_code == 404
    assert call("GET", SANYA, "/links/shared").json()["shares"] == []


@pytest.mark.parametrize("person, expected, says", [
    (SANJEEV, (422, "NOT_ACTIVE_VIEWER"), "disabled"),
    (MAYA, (422, "NOT_ACTIVE_VIEWER"), "add them to the workspace instead"),
    (KIRAN, (422, "NOT_ACTIVE_VIEWER"), "already sees"),
    (RIYA, (422, "NOT_ACTIVE_VIEWER"), "Admins"),
    (ZED, (422, "NOT_ACTIVE_VIEWER"), "active Viewer of your company"),  # another company's viewer
    (999, (422, "NOT_ACTIVE_VIEWER"), "active Viewer of your company"),
])
def test_only_active_viewers_of_the_company_can_be_given_a_link(person, expected, says):
    response = share(MEERA, NL_DEC, person)
    assert error(response) == expected and says in response.json()["message"]


def test_a_viewer_already_in_the_workspace_needs_no_share():
    assert error(share(DEV, DEV_IG, VIK)) == (409, "ALREADY_IN_WORKSPACE")


@pytest.mark.parametrize("who, link, expected", [
    (DEV, DEV_IG, (200, None)),  # a member: their own link
    (DEV, MAYA_SMS, (403, "NOT_LINK_OWNER")),  # not someone else's
    (MEERA, MAYA_SMS, (200, None)),  # the workspace's coordinator: any link in it
    (KIRAN, DEV_IG, (403, "CANT_SHARE_LINK")),  # a coordinator, but not of this workspace
    (VIK, DEV_IG, (403, "FORBIDDEN_ROLE")),  # viewers share nothing
    (RIYA, DEV_IG, (403, "FORBIDDEN_ROLE")),
    (OMAR, DEV_IG, (404, "LINK_NOT_FOUND")),  # another company's link doesn't exist for him
])
def test_who_may_share(who, link, expected):
    response = share(who, link, LEELA)
    assert (response.status_code, response.json().get("error")) == expected


def test_links_in_trash_or_archived_workspaces_cant_be_shared_but_shares_can_always_be_removed():
    assert share(MEERA, NL_DEC, LEELA).status_code == 200
    assert call("DELETE", MEERA, f"/links/{NL_DEC}").status_code == 200
    assert error(share(MEERA, NL_DEC, VIK)) == (409, "LINK_IN_TRASH")
    assert call("GET", LEELA, f"/links/{NL_DEC}").status_code == 404  # Trash is private: her share stops too
    assert call("GET", LEELA, "/links/shared").json()["shares"] == []
    assert call("POST", MEERA, f"/links/{NL_DEC}/restore").status_code == 200
    assert call("GET", LEELA, f"/links/{NL_DEC}").status_code == 200  # back with the link

    sql("UPDATE workspaces SET archived_at = now() WHERE id = :w", w=NEWSLETTER)
    assert error(share(MEERA, NL_OLD, LEELA)) == (409, "WORKSPACE_ARCHIVED")
    assert call("DELETE", MEERA, f"/links/{NL_DEC}/shares/{LEELA}").status_code == 200
    assert call("GET", LEELA, f"/links/{NL_DEC}").status_code == 404


def test_sharing_again_changes_the_end_date_and_every_change_is_in_the_history():
    assert share(DEV, DEV_IG, LEELA, days=7).status_code == 200
    longer = share(MEERA, DEV_IG, LEELA, expires_at=(datetime.now(timezone.utc) + timedelta(days=90)).isoformat()).json()["shares"]
    assert len(longer) == 1 and longer[0]["shared_by"] == "Meera Shah"
    assert timedelta(days=89) < datetime.fromisoformat(longer[0]["expires_at"]) - datetime.now(timezone.utc)
    assert call("DELETE", DEV, f"/links/{DEV_IG}/shares/{LEELA}").status_code == 200
    history = [(h["action"], h["by"], h["detail"].get("with")) for h in call("GET", DEV, f"/links/{DEV_IG}").json()["history"]]
    assert history[:3] == [("unshared", "Dev Mehta", "Leela Menon"), ("shared", "Meera Shah", "Leela Menon"),
                           ("shared", "Dev Mehta", "Leela Menon")]
    assert error(call("DELETE", DEV, f"/links/{DEV_IG}/shares/{LEELA}")) == (404, "SHARE_NOT_FOUND")


@pytest.mark.parametrize("body", [
    {"expires_at": "2020-01-01T00:00:00Z"},  # in the past
    {"expires_at": (datetime.now(timezone.utc) + timedelta(days=400)).isoformat()},  # over a year
])
def test_end_dates_must_be_within_a_year(body):
    assert error(share(MEERA, NL_DEC, LEELA, **body)) == (422, "SHARE_END_INVALID")


def test_days_outside_one_to_365_are_refused():
    for days in (0, 366):
        assert share(MEERA, NL_DEC, LEELA, days=days).status_code == 400  # the app's VALIDATION_ERROR


def test_only_the_owner_and_coordinators_remove_or_see_shares():
    assert share(DEV, DEV_IG, LEELA).status_code == 200
    assert error(call("DELETE", MAYA, f"/links/{DEV_IG}/shares/{LEELA}")) == (403, "CANT_SHARE_LINK")
    assert error(call("DELETE", VIK, f"/links/{DEV_IG}/shares/{LEELA}")) == (403, "FORBIDDEN_ROLE")
    assert call("GET", MAYA, f"/links/{DEV_IG}").json()["shares"] == []  # another member: not who it's shared with
    assert call("GET", VIK, f"/links/{DEV_IG}").json()["shares"] == []
    assert len(call("GET", MEERA, f"/links/{DEV_IG}").json()["shares"]) == 1


def test_the_share_picker_lists_who_can_be_picked_and_why_not_the_others():
    assert share(MEERA, NL_DEC, LEELA).status_code == 200
    people = {c["full_name"]: c for c in call("GET", MEERA, f"/links/{NL_DEC}/share-candidates").json()["candidates"]}
    assert people["Leela Menon"]["selectable"] and people["Leela Menon"]["shared_until"]
    assert people["Vik Rao"]["selectable"] and people["Vik Rao"]["shared_until"] is None  # not in Newsletter
    assert people["Sanya Roy"]["reason"] == "Viewer · invite not accepted yet"
    assert people["Sanjeev Tiwari"]["reason"] == "Viewer · disabled"
    assert people["Maya Nair"]["reason"] == "Member · add them to the workspace instead"
    assert "Riya Kapoor" not in people and "Meera Shah" not in people and "Zed Khan" not in people
    first = list(people)
    assert first[:2] == ["Leela Menon", "Vik Rao"]  # pickable ones first
    found = call("GET", MEERA, f"/links/{NL_DEC}/share-candidates", params={"q": "sanj"}).json()["candidates"]
    assert [c["full_name"] for c in found] == ["Sanjeev Tiwari"]
    assert error(call("GET", DEV, f"/links/{MAYA_SMS}/share-candidates")) == (403, "NOT_LINK_OWNER")


# ---------- Row-level security on its own (FR-S4) ----------


def as_leela(query: str, **params):
    return as_app(query, company=1, user=LEELA, role="viewer", **params)


def test_postgres_shows_a_shared_link_only_while_the_share_lasts_and_the_viewer_is_active():
    assert [r.code for r in as_leela("SELECT code FROM links")] == []
    sql("INSERT INTO link_shares(company_id, link_id, user_id, shared_by, expires_at) VALUES (1, :l, :u, :m, now() + interval '1 day')",
        l=NL_DEC, u=LEELA, m=MEERA)
    assert [r.code for r in as_leela("SELECT code FROM links")] == ["nl-dec"]
    assert as_leela("SELECT snip_shared_workspace(:w)", w=NEWSLETTER) == [("Newsletter",)]
    assert as_leela("SELECT snip_shared_workspace(:w)", w=DIWALI) == [(None,)]  # nothing shared from there
    assert as_leela("SELECT count(*) FROM workspaces")[0][0] == 0  # the name only, not the workspace
    sql("UPDATE users SET disabled_at = now(), is_active = false WHERE id = :u", u=LEELA)
    assert as_leela("SELECT count(*) FROM links")[0][0] == 0  # "AND the user is active"
    sql("UPDATE users SET disabled_at = NULL, is_active = true WHERE id = :u", u=LEELA)
    sql("UPDATE link_shares SET created_at = now() - interval '2 days', expires_at = now() - interval '1 second'")
    assert as_leela("SELECT count(*) FROM links")[0][0] == 0
    assert as_leela("SELECT count(*) FROM clicks")[0][0] == 0


def test_postgres_refuses_shares_the_api_would_refuse():
    insert = ("INSERT INTO link_shares(link_id, user_id, shared_by, expires_at) "
              "VALUES (:l, :u, :me, now() + interval '30 days')")
    as_dev = dict(company=1, user=DEV, role="member")
    for link, person in [(MAYA_SMS, LEELA),  # not his link
                         (DEV_IG, MAYA),  # not a viewer
                         (DEV_IG, SANYA),  # not active
                         (DEV_IG, SANJEEV)]:  # disabled
        with pytest.raises(Exception, match="row-level security"):
            as_app(insert, l=link, u=person, me=DEV, **as_dev)
    with pytest.raises(Exception, match="row-level security"):  # in someone else's name
        as_app(insert, l=DEV_IG, u=LEELA, me=MEERA, **as_dev)
    with pytest.raises(Exception, match="row-level security"):  # a viewer can't share with herself
        as_leela(insert, l=NL_DEC, u=LEELA, me=LEELA)
    assert as_app(insert, l=DEV_IG, u=LEELA, me=DEV, **as_dev) == 1
    with pytest.raises(Exception, match="permission denied"):  # who and which link never change
        as_app("UPDATE link_shares SET user_id = :u", u=VIK, **as_dev)
    assert as_leela("DELETE FROM link_shares") == 0  # she sees her share, but can't remove it
    assert as_app("SELECT count(*) FROM link_shares", company=1, user=MAYA, role="member")[0][0] == 0


# ---------- Stats (FR-L6) ----------


def add_clicks(link: int, *rows: tuple) -> None:
    """rows: (at, referrer, device, country, ip, is_bot)"""
    for at, referrer, device, country, ip, bot in rows:
        sql("INSERT INTO clicks(company_id, link_id, at, referrer, device, country, ip_hash, is_bot) "
            "VALUES (1, :l, :at, :r, :d, :c, :h, :b)", l=link, at=at, r=referrer, d=device, c=country, h=ip * 32, b=bot)


def test_stats_count_people_not_bots_and_days_are_the_viewers_days():
    ist = ZoneInfo("Asia/Kolkata")
    now = datetime.now(timezone.utc)
    today_ist = datetime.combine(datetime.now(ist).date(), time(), tzinfo=ist)
    add_clicks(DEV_IG,
               (today_ist + timedelta(seconds=1), "instagram", "iOS", "IN", "a", False),  # IST today; UTC yesterday
               (now - timedelta(days=1), "instagram", "Android", "IN", "b", False),
               (now - timedelta(days=1), "google", "Android", None, "a", False),
               (now - timedelta(days=2), "whatsapp", "iOS", "AE", "c", False),
               (now - timedelta(days=2), "direct", "Other", None, "d", True),  # a preview bot
               (now - timedelta(days=40), "instagram", "iOS", "IN", "e", False))  # outside 30 days
    stats = call("GET", VIK, f"/links/{DEV_IG}/stats", params={"days": 30, "tz": "Asia/Kolkata"}).json()
    assert (stats["clicks"], stats["unique_visitors"], stats["bots"]) == (4, 3, 1)
    assert stats["top_source"] == "instagram"
    assert stats["sources"] == [{"name": "instagram", "clicks": 2}, {"name": "google", "clicks": 1}, {"name": "whatsapp", "clicks": 1}]
    assert stats["devices"] == [{"name": "Android", "clicks": 2}, {"name": "iOS", "clicks": 2}]
    assert stats["countries"] == [{"name": "IN", "clicks": 2}, {"name": "AE", "clicks": 1}, {"name": "Unknown", "clicks": 1}]
    assert len(stats["per_day"]) == 30 and stats["per_day"][-1]["day"] == datetime.now(ist).date().isoformat()
    assert stats["per_day"][-1]["clicks"] >= 1  # the 00:00:01 IST click is today's there
    assert sum(d["clicks"] for d in stats["per_day"]) == 4
    week = call("GET", MEERA, f"/links/{DEV_IG}/stats", params={"days": 7}).json()
    assert len(week["per_day"]) == 7 and week["time_zone"] == "UTC" and week["clicks"] == 4


def test_stats_follow_who_can_see_the_link():
    add_clicks(NL_DEC, (datetime.now(timezone.utc), "direct", "iOS", None, "a", False))
    assert error(call("GET", LEELA, f"/links/{NL_DEC}/stats")) == (404, "LINK_NOT_FOUND")
    share(MEERA, NL_DEC, LEELA)
    assert call("GET", LEELA, f"/links/{NL_DEC}/stats").json()["clicks"] == 1  # "only that link's stats"
    assert error(call("GET", LEELA, f"/links/{NL_OLD}/stats")) == (404, "LINK_NOT_FOUND")
    assert error(call("GET", OMAR, f"/links/{NL_DEC}/stats")) == (404, "LINK_NOT_FOUND")
    assert error(call("GET", RIYA, f"/links/{NL_DEC}/stats")) == (403, "FORBIDDEN_ROLE")  # admins don't see links


def test_bad_periods_and_time_zones_are_refused():
    assert error(call("GET", MEERA, f"/links/{DEV_IG}/stats", params={"tz": "Mars/Olympus"})) == (400, "BAD_TIME_ZONE")
    assert call("GET", MEERA, f"/links/{DEV_IG}/stats", params={"days": 0}).status_code == 400
    assert call("GET", MEERA, f"/links/{DEV_IG}/stats", params={"days": 366}).status_code == 400


def test_lists_show_clicks_in_the_last_30_days():
    now = datetime.now(timezone.utc)
    add_clicks(DEV_IG, (now, "direct", "iOS", None, "a", False), (now, "direct", "iOS", None, "b", True),
               (now - timedelta(days=31), "direct", "iOS", None, "c", False))
    rows = {link["code"]: link["clicks_30d"] for link in call("GET", VIK, "/links").json()["links"]}
    assert rows == {"dev-ig": 1, "maya-sms": 0}
    assert call("GET", DEV, f"/links/{DEV_IG}").json()["clicks_30d"] == 1


# ---------- CSV ----------


def test_a_links_clicks_as_csv_without_the_ip_hash():
    add_clicks(DEV_IG, (datetime.now(timezone.utc) - timedelta(hours=2), "instagram", "iOS", "IN", "a", False),
               (datetime.now(timezone.utc) - timedelta(minutes=5), "google", "Android", None, "b", False),
               (datetime.now(timezone.utc) - timedelta(minutes=5), "direct", "Other", None, "c", True))
    response = call("GET", VIK, f"/links/{DEV_IG}/clicks.csv", params={"tz": "Asia/Kolkata"})
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="snip-dev-ig-clicks-30d.csv"'
    lines = response.content.decode("utf-8-sig").splitlines()
    assert lines[0] == "Time,Source,Device,Country"
    assert [line.split(",")[1:] for line in lines[1:]] == [["google", "Android", ""], ["instagram", "iOS", "IN"]]
    assert lines[1].split(",")[0].endswith("+05:30")  # times in the viewer's zone
    assert "a" * 32 not in response.text


def test_the_links_page_as_csv_and_no_formulas_in_cells():
    sql("UPDATE links SET title = '=HYPERLINK(\"https://evil.example\",\"Click\")' WHERE id = :l", l=DEV_IG)
    add_clicks(DEV_IG, (datetime.now(timezone.utc), "direct", "iOS", None, "a", False))
    response = call("GET", VIK, "/links/export.csv", params={"workspace_id": DIWALI, "sort": "oldest"})
    assert response.status_code == 200
    rows = response.content.decode("utf-8-sig").splitlines()
    assert rows[0] == "Short link,Title,Destination,Workspace,Owner,Tags,Created,Status,Clicks (30 days)"
    assert rows[1].startswith(f"{config.SHORT_LINK_BASE_URL}/dev-ig,\"'=HYPERLINK(") and rows[1].endswith(",live,1")
    assert len(rows) == 3  # Diwali's two links; Vik can't see Newsletter's
    assert call("GET", LEELA, "/links/export.csv").content.decode("utf-8-sig").splitlines()[1:] == []
    assert error(call("GET", RIYA, "/links/export.csv")) == (403, "FORBIDDEN_ROLE")


def test_shared_with_me_as_csv():
    share(MEERA, NL_DEC, LEELA)
    lines = call("GET", LEELA, "/links/shared.csv").content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("Short link,Title,Destination,Workspace,Shared by")
    assert lines[1].split(",")[3:5] == ["Newsletter", "Meera Shah"]


@pytest.mark.parametrize("value, written", [
    ("=1+1", "'=1+1"), ("+91 98", "'+91 98"), ("-2", "'-2"), ("@SUM(A1)", "'@SUM(A1)"), ("Diwali", "Diwali"), (None, ""), (5, "5"),
])
def test_csv_cells_never_start_a_formula(value, written):
    assert cell(value) == written


# ---------- The per-link limit alert ----------


def test_a_coordinator_sees_an_alert_when_a_link_goes_over_its_limit(monkeypatch):
    monkeypatch.setattr(rate_limit, "REDIRECT_CODE", rate_limit.Rule("code", 3, 60, fail_open=True))  # 5,000 really
    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"testclient"})
    codes = [api().get("/dev-ig", headers={"X-Forwarded-For": f"10.0.0.{n}"}, follow_redirects=False).status_code for n in range(6)]
    assert codes == [302, 302, 302, 429, 429, 429]
    assert one("SELECT count(*) FROM link_alerts") == 1  # once a minute, not once per refusal

    [alert] = call("GET", MEERA, "/links/alerts").json()["alerts"]
    assert (alert["code"], alert["limit"]) == ("dev-ig", 3)
    assert len(call("GET", MEERA, f"/links/{DEV_IG}").json()["alerts"]) == 1
    for someone in (DEV, VIK, KIRAN):  # the owner, a viewer, a coordinator of another workspace
        assert call("GET", someone, "/links/alerts").json()["alerts"] == []
        assert call("GET", someone, f"/links/{DEV_IG}").json()["alerts"] == []


def test_only_the_system_writes_alerts():
    with pytest.raises(Exception, match="row-level security"):
        as_app("INSERT INTO link_alerts(link_id, window_start) VALUES (:l, now())", company=1, user=MEERA, role="coordinator", l=DEV_IG)
    assert as_app("INSERT INTO link_alerts(link_id, window_start) VALUES (:l, now())", company=1, role=SYSTEM, l=DEV_IG) == 1
    assert as_app("SELECT count(*) FROM link_alerts", company=2, role=SYSTEM)[0][0] == 0  # other companies see none
