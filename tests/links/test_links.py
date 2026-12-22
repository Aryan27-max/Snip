"""Phase 8: links (PRD v1.1 FR-L1–L5, FR-T5, AC5, and the permission matrix's link rows).

Part 1 goes through the API; part 2 runs plain SQL as snip_app so Postgres is proven on its own.

The world: tests/helpers.py seeds company 1 (1 Riya admin, 2 Meera coordinator, 3 Dev member, 5 Ina invited)
and company 2 (4 Olga admin). The fixture adds 6 Vik viewer, 7 Kiran coordinator, 8 Dina member (disabled
later), 9 Omar coordinator (company 2) and 10 Maya member. Meera's workspace "Diwali" has Dev, Maya and Dina as
members and Vik as a viewer. Kiran isn't in it: as a company coordinator he sees it, read-only.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import config
import main
from helpers import api, as_app, as_user, one, sql
from services.links.links import ALPHABET, RESERVED, ALIAS_SHAPE

RIYA, MEERA, DEV, OLGA, INA, VIK, KIRAN, DINA, OMAR, MAYA = range(1, 11)


@pytest.fixture(autouse=True)
def world():
    sql("INSERT INTO users(company_id, role_id, full_name, email, is_active) VALUES "
        "(1, 4, 'Vik Rao', 'vik@sniptest.in', true), (1, 2, 'Kiran Iyer', 'kiran@sniptest.in', true), "
        "(1, 3, 'Dina Bose', 'dina@sniptest.in', true), (2, 2, 'Omar Ali', 'omar@otherco.in', true), "
        "(1, 3, 'Maya Nair', 'maya@sniptest.in', true)")
    members = [{"user_id": DEV, "role": "member"}, {"user_id": MAYA, "role": "member"},
               {"user_id": DINA, "role": "member"}, {"user_id": VIK, "role": "viewer"}]
    response = api().post("/workspaces", headers=as_user(MEERA), json={"name": "Diwali", "members": members})
    assert response.status_code == 201, response.text
    assert api().post("/workspaces", headers=as_user(OMAR), json={"name": "Other"}).status_code == 201


WS, OTHER_WS = 1, 2


def make(as_who=DEV, destination="https://acme.in/sale", workspace=WS, **extra):
    return api().post("/links", headers=as_user(as_who), json={"workspace_id": workspace, "destination": destination, **extra})


def link(as_who=DEV, **extra) -> dict:
    response = make(as_who, **extra)
    assert response.status_code == 201, response.text
    return response.json()


def listing(as_who, **params) -> dict:
    response = api().get("/links", headers=as_user(as_who), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def error(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


# ---------- 1. Through the API ----------


def test_a_member_creates_a_link_with_a_random_code():
    made = link(title="  Diwali   Sale ", tags=["Diwali", " Social Media ", "diwali"])
    assert len(made["code"]) == 7 and set(made["code"]) <= set(ALPHABET)
    assert made["short_url"] == f"{config.SHORT_LINK_BASE_URL}/{made['code']}"
    assert (made["title"], made["tags"]) == ("Diwali Sale", ["diwali", "social-media"])
    assert made["owner"]["id"] == DEV and made["can_edit"] is True and made["my_role"] == "member"
    assert [(h["action"], h["by"]) for h in made["history"]] == [("created", "Dev Mehta")]
    assert made["visible_to"] == {"workspace": "Diwali", "people": 5}


@pytest.mark.parametrize("who, alias, expected", [
    (DEV, "ab", (403, "SHORT_ALIAS_COORDINATOR_ONLY")),   # 3 or fewer: coordinators only
    (DEV, "abc", (403, "SHORT_ALIAS_COORDINATOR_ONLY")),
    (DEV, "Admin", (400, "ALIAS_RESERVED")),
    (MEERA, "api", (400, "ALIAS_RESERVED")),               # even coordinators
    (DEV, "-diwali", (400, "ALIAS_INVALID")),
    (DEV, "diwali-", (400, "ALIAS_INVALID")),
    (DEV, "di_wali", (400, "ALIAS_INVALID")),
    (DEV, "diwali+", (400, "ALIAS_INVALID")),              # "+" is the preview suffix (FR-R4)
    (DEV, "a" * 41, (400, "ALIAS_INVALID")),
])
def test_alias_rules(who, alias, expected):
    assert error(make(who, alias=alias)) == expected
    assert one("SELECT count(*) FROM links") == 0


def test_aliases_are_global_and_case_blind():
    assert link(MEERA, alias="dw")["code"] == "dw"  # a coordinator may use short ones
    assert link(alias="Diwali-26")["code"] == "Diwali-26"
    assert error(make(MAYA, alias="DIWALI-26")) == (409, "ALIAS_TAKEN")
    assert error(make(MEERA, alias="DW")) == (409, "ALIAS_TAKEN")
    # Another company can't take it either (FR-T5: codes are platform-wide)…
    assert error(make(OMAR, workspace=OTHER_WS, alias="diwali-26")) == (409, "ALIAS_TAKEN")
    # …and the check says so before submitting.
    check = api().get("/links/alias-check", headers=as_user(OMAR), params={"alias": "diwali-26", "workspace_id": OTHER_WS}).json()
    assert check == {"available": False, "error": "ALIAS_TAKEN", "message": "'diwali-26' is already taken."}
    free = api().get("/links/alias-check", headers=as_user(DEV), params={"alias": "lamps-2026", "workspace_id": WS}).json()
    assert free["available"] is True


@pytest.mark.parametrize("destination", [
    "ftp://acme.in/file", "javascript:alert(1)", "data:text/html,hi", "acme.in/sale", "https://", "http:///path",
    "https://bank.com@evil.example/", "https://acme.in/a b", "https://acme.in:99999/", "https://acme.in/\x00",
    f"{config.SHORT_LINK_BASE_URL}/dw", "https://acme.in/" + "x" * 2048,
])
def test_bad_destinations(destination):
    assert error(make(destination=destination)) == (400, "DESTINATION_INVALID")


def test_bad_tags_and_titles():
    assert error(make(tags=["a/b"])) == (400, "TAG_INVALID")
    assert error(make(tags=[f"t{i}" for i in range(11)])) == (400, "TAG_INVALID")
    assert error(make(title="x" * 201)) == (400, "TITLE_INVALID")


@pytest.mark.parametrize("who, workspace, expected", [
    (VIK, WS, (403, "FORBIDDEN_ROLE")),          # viewers never create
    (RIYA, WS, (403, "FORBIDDEN_ROLE")),         # admins use the admin console
    (KIRAN, WS, (403, "CANT_CREATE_HERE")),      # a coordinator, but not of this workspace
    (OMAR, WS, (404, "WORKSPACE_NOT_FOUND")),    # another company's workspace doesn't exist for him
    (DEV, OTHER_WS, (404, "WORKSPACE_NOT_FOUND")),
])
def test_who_can_create_where(who, workspace, expected):
    assert error(make(who, workspace=workspace)) == expected


def test_members_edit_only_their_own_links_coordinators_any():
    devs, meeras = link(), link(MEERA)
    path = f"/links/{devs['id']}"
    assert error(api().patch(f"/links/{meeras['id']}", headers=as_user(DEV), json={"title": "Mine now"})) == (403, "NOT_LINK_OWNER")
    assert error(api().patch(path, headers=as_user(MAYA), json={"title": "x"})) == (403, "NOT_LINK_OWNER")
    assert error(api().patch(path, headers=as_user(VIK), json={"title": "x"})) == (403, "FORBIDDEN_ROLE")
    assert error(api().patch(path, headers=as_user(KIRAN), json={"title": "x"})) == (403, "CANT_CHANGE_LINK")
    edited = api().patch(path, headers=as_user(MEERA), json={"destination": "https://acme.in/new", "tags": ["x"]}).json()
    assert edited["destination"] == "https://acme.in/new" and edited["updated_by"] == "Meera Shah"
    assert edited["history"][0] == {"action": "edited", "by": "Meera Shah", "at": edited["history"][0]["at"],
                                    "detail": {"destination": ["https://acme.in/sale", "https://acme.in/new"], "tags": [[], ["x"]]}}
    assert edited["code"] == devs["code"]  # FR-L3: the code never changes


def test_the_list_shows_what_each_person_may_do():
    devs, meeras = link(title="B"), link(MEERA, title="A")
    rows = {row["id"]: row for row in listing(DEV, workspace_id=WS)["links"]}
    assert rows[devs["id"]]["can_edit"] is True and rows[meeras["id"]]["can_edit"] is False  # "View only"
    for who in (VIK, KIRAN):  # a viewer, and a coordinator who isn't in the workspace: everything, read-only
        rows = listing(who)["links"]
        assert len(rows) == 2 and not any(r["can_edit"] for r in rows)
    assert [r["title"] for r in listing(DEV, sort="title")["links"]] == ["A", "B"]
    assert listing(OMAR)["links"] == []


def test_company_b_gets_nothing_of_company_a():
    made = link()
    for method, path, body in [
        ("get", f"/links/{made['id']}", None),
        ("patch", f"/links/{made['id']}", {"title": "x"}),
        ("delete", f"/links/{made['id']}", None),
        ("post", f"/links/{made['id']}/owner", {"user_id": OMAR}),
    ]:
        response = getattr(api(), method)(path, headers=as_user(OMAR), **({"json": body} if body else {}))
        assert error(response) == (404, "LINK_NOT_FOUND")
    assert listing(OMAR, q=made["code"])["counts"] == {"all": 0, "mine": 0, "owner_disabled": 0, "trash": 0}


def test_search_tag_and_tabs():
    link(title="Diwali WhatsApp", tags=["diwali"])
    link(MAYA, alias="lamps-26", destination="https://acme.in/c/brass-lamps")
    dinas = link(DINA, title="Gift cards")
    assert [r["code"] for r in listing(DEV, q="BRASS")["links"]] == ["lamps-26"]  # destination, any case
    assert [r["title"] for r in listing(DEV, tag="diwali")["links"]] == ["Diwali WhatsApp"]
    assert listing(DEV, q="100%")["links"] == []  # % is a character, not a wildcard
    sql("UPDATE users SET is_active = false, disabled_at = now() WHERE id = :u", u=DINA)
    api().delete(f"/links/{link()['id']}", headers=as_user(DEV))
    counts = listing(MEERA)["counts"]
    assert counts == {"all": 3, "mine": 0, "owner_disabled": 1, "trash": 1}
    assert [r["id"] for r in listing(MEERA, view="owner_disabled")["links"]] == [dinas["id"]]
    assert listing(DEV)["counts"]["mine"] == 1


def test_trash_restore_and_privacy():
    devs = link()
    trashed = api().delete(f"/links/{devs['id']}", headers=as_user(DEV)).json()
    assert trashed["deleted_by"] == "Dev Mehta" and trashed["can_restore"] is True
    erase = datetime.fromisoformat(trashed["erase_at"]) - datetime.fromisoformat(trashed["deleted_at"])
    assert erase == timedelta(days=config.TRASH_DAYS)
    assert error(api().delete(f"/links/{devs['id']}", headers=as_user(DEV))) == (409, "LINK_IN_TRASH")
    assert error(api().patch(f"/links/{devs['id']}", headers=as_user(DEV), json={"title": "x"})) == (409, "LINK_IN_TRASH")
    # Trash is private: the owner and the workspace's coordinators see it; other members and viewers don't.
    assert [r["id"] for r in listing(MEERA, view="trash")["links"]] == [devs["id"]]
    for who in (MAYA, VIK, KIRAN):
        assert listing(who, view="trash")["links"] == []
        assert error(api().get(f"/links/{devs['id']}", headers=as_user(who))) == (404, "LINK_NOT_FOUND")
    assert listing(DEV)["links"] == []  # out of the live list
    restored = api().post(f"/links/{devs['id']}/restore", headers=as_user(DEV)).json()
    assert restored["deleted_at"] is None and [h["action"] for h in restored["history"]] == ["restored", "trashed", "created"]


def test_after_30_days_it_cant_come_back_and_the_safety_net_erases_it_a_day_later():
    """Normally its delayed message erases it at 30 days (test_delayed_jobs.py). If that message never went out,
    the clean-up job erases it TRASH_BACKSTOP_HOURS later."""
    from services.cleanup import remove_expired

    old, recent = link(), link()
    for item in (old, recent):
        api().delete(f"/links/{item['id']}", headers=as_user(DEV))
    sql("UPDATE links SET deleted_at = now() - make_interval(days => :d) WHERE id = :id", d=config.TRASH_DAYS, id=old["id"])
    assert error(api().post(f"/links/{old['id']}/restore", headers=as_user(DEV))) == (410, "LINK_ERASED")
    assert asyncio.run(remove_expired())["erased_links"] == 0  # 30 days: the message's job, not the clean-up's
    sql("UPDATE links SET deleted_at = now() - make_interval(days => :d, hours => :h, mins => 1) WHERE id = :id",
        d=config.TRASH_DAYS, h=config.TRASH_BACKSTOP_HOURS, id=old["id"])
    assert asyncio.run(remove_expired())["erased_links"] == 1
    assert [r[0] for r in sql("SELECT id FROM links")] == [recent["id"]]
    assert one("SELECT count(*) FROM link_events WHERE link_id = :id", id=old["id"]) == 0  # its history goes with it


def test_a_coordinator_hands_a_disabled_persons_link_to_someone():
    dinas = link(DINA)
    sql("UPDATE users SET is_active = false, disabled_at = now() WHERE id = :u", u=DINA)
    path = f"/links/{dinas['id']}/owner"
    assert error(api().post(path, headers=as_user(DEV), json={"user_id": DEV})) == (403, "NOT_WORKSPACE_COORDINATOR")
    assert error(api().post(path, headers=as_user(MEERA), json={"user_id": VIK})) == (400, "OWNER_NOT_IN_WORKSPACE")
    assert error(api().post(path, headers=as_user(MEERA), json={"user_id": KIRAN})) == (400, "OWNER_NOT_IN_WORKSPACE")
    assert error(api().post(path, headers=as_user(MEERA), json={"user_id": OMAR})) == (400, "OWNER_NOT_IN_WORKSPACE")
    given = api().post(path, headers=as_user(MEERA), json={"user_id": DEV}).json()
    assert given["owner"]["id"] == DEV
    assert given["history"][0]["detail"] == {"owner": ["Dina Bose", "Dev Mehta"]}
    assert api().patch(f"/links/{dinas['id']}", headers=as_user(DEV), json={"title": "Now mine"}).status_code == 200


def test_history_is_for_the_owner_and_coordinators():
    devs = link()
    assert api().get(f"/links/{devs['id']}", headers=as_user(MEERA)).json()["history"] != []
    for who in (MAYA, VIK):
        seen = api().get(f"/links/{devs['id']}", headers=as_user(who)).json()
        assert (seen["history"], seen["history_visible"]) == ([], False)


def test_nothing_changes_in_an_archived_workspace():
    devs = link()
    api().post(f"/workspaces/{WS}/archive", headers=as_user(MEERA))
    assert error(make()) == (409, "WORKSPACE_ARCHIVED")
    assert error(api().patch(f"/links/{devs['id']}", headers=as_user(DEV), json={"title": "x"})) == (409, "WORKSPACE_ARCHIVED")
    assert error(api().delete(f"/links/{devs['id']}", headers=as_user(MEERA))) == (409, "WORKSPACE_ARCHIVED")
    assert listing(DEV)["links"][0]["can_edit"] is False


def test_workspaces_count_their_live_links():
    link(), link(MEERA)
    api().delete(f"/links/{link()['id']}", headers=as_user(DEV))
    assert api().get("/workspaces", headers=as_user(VIK)).json()["workspaces"][0]["links"] == 2


def test_every_api_path_is_a_reserved_word():
    """Short links live at the root next to the API: none may hide an API route."""
    first_parts = {path.strip("/").split("/")[0] for path in main.app.openapi()["paths"]} | {"docs", "redoc"}
    for part in first_parts:
        assert part.lower() in RESERVED or not ALIAS_SHAPE.fullmatch(part), part


# ---------- 2. Postgres by itself (plain SQL as snip_app) ----------


def as_person(user_id: int, role: str) -> dict:
    return {"company": 1, "user": user_id, "role": role}


def test_rls_ac5_a_member_updating_someone_elses_link_changes_zero_rows():
    devs, meeras = link(), link(MEERA)
    maya = as_person(MAYA, "member")
    assert as_app("UPDATE links SET title = 'Hacked'", **maya) == 0
    assert as_app("UPDATE links SET deleted_at = now() WHERE id = :id", **maya, id=devs["id"]) == 0
    assert as_app("UPDATE links SET title = 'Mine' WHERE id = :id", **as_person(DEV, "member"), id=meeras["id"]) == 0
    assert as_app("UPDATE links SET title = 'Fine' WHERE id = :id", **as_person(DEV, "member"), id=devs["id"]) == 1
    with pytest.raises(Exception, match="row-level security"):  # a member can't give their link away
        as_app("UPDATE links SET owner_id = :o WHERE id = :id", **as_person(DEV, "member"), o=MAYA, id=devs["id"])


def test_rls_the_code_never_changes():
    devs = link()
    with pytest.raises(Exception, match="permission denied for table links"):
        as_app("UPDATE links SET code = 'stolen' WHERE id = :id", **as_person(MEERA, "coordinator"), id=devs["id"])
    with pytest.raises(Exception, match="permission denied for table links"):
        as_app("UPDATE links SET workspace_id = :w WHERE id = :id", **as_person(MEERA, "coordinator"), w=WS, id=devs["id"])


@pytest.mark.parametrize("who, role, owner, code", [
    (VIK, "viewer", VIK, "viewer-link"),        # viewers never create
    (DEV, "member", MAYA, "in-her-name"),       # only as yourself
    (DEV, "member", DEV, "abc"),                # 3 characters: coordinators only (FR-L2), in the database too
    (KIRAN, "coordinator", KIRAN, "kiran-x"),   # not in this workspace
])
def test_rls_refuses_these_new_links(who, role, owner, code):
    with pytest.raises(Exception, match="row-level security"):
        as_app("INSERT INTO links(workspace_id, owner_id, code, destination) VALUES (:w, :o, :c, 'https://x.in')",
               **as_person(who, role), w=WS, o=owner, c=code)


def test_rls_trash_and_history_are_private_and_only_the_system_erases():
    devs = link()
    api().delete(f"/links/{devs['id']}", headers=as_user(DEV))
    assert as_app("SELECT id FROM links", **as_person(MAYA, "member")) == []
    assert as_app("SELECT id FROM links", **as_person(MEERA, "coordinator")) == [(devs["id"],)]
    assert as_app("SELECT count(*) FROM link_events", **as_person(MAYA, "member")) == [(0,)]
    assert as_app("DELETE FROM links", **as_person(MEERA, "coordinator")) == 0
    with pytest.raises(Exception, match="permission denied"):  # history can't be rewritten
        as_app("DELETE FROM link_events", **as_person(MEERA, "coordinator"))
    assert as_app("SELECT snip_code_taken(:c)", company=2, user=OMAR, role="coordinator", c=devs["code"].upper()) == [(True,)]
