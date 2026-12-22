"""Phase 7: workspaces (PRD v1.1 FR-W1–W3, permission matrix rows "Create / archive workspace" and
"Add / remove people in a workspace").

Part 1 goes through the API. Part 2 runs plain SQL as snip_app, to prove Postgres refuses the same things
on its own (the PRD wants each layer proven independently).

The world: tests/helpers.py seeds company 1 (1 Riya admin, 2 Meera coordinator, 3 Dev member, 5 Ina invited)
and company 2 (4 Olga admin). The fixture below adds 6 Vik viewer, 7 Kiran coordinator, 8 Dina disabled
member (company 1) and 9 Omar coordinator (company 2).
"""

import pytest

from database.tenant import SYSTEM
from helpers import api, as_app, as_user, one, sql

RIYA, MEERA, DEV, OLGA, INA, VIK, KIRAN, DINA, OMAR = 1, 2, 3, 4, 5, 6, 7, 8, 9


@pytest.fixture(autouse=True)
def more_people():
    sql("INSERT INTO users(company_id, role_id, full_name, email, is_active, disabled_at) VALUES "
        "(1, 4, 'Vik Rao', 'vik@sniptest.in', true, NULL), "
        "(1, 2, 'Kiran Iyer', 'kiran@sniptest.in', true, NULL), "
        "(1, 3, 'Dina Bose', 'dina@sniptest.in', false, now()), "
        "(2, 2, 'Omar Ali', 'omar@otherco.in', true, NULL)")
    assert one("SELECT max(id) FROM users") == OMAR


def create(as_who=MEERA, name="Diwali Campaign 2026", members=None, description="Sale links"):
    return api().post("/workspaces", headers=as_user(as_who),
                      json={"name": name, "description": description, "members": members or []})


def diwali() -> dict:
    """Meera's workspace with Dev as a member and Vik as a viewer."""
    response = create(members=[{"user_id": DEV, "role": "member"}, {"user_id": VIK, "role": "viewer"}])
    assert response.status_code == 201, response.text
    return response.json()


def roles(workspace: dict) -> dict[int, str]:
    return {m["user_id"]: m["role"] for m in workspace["members"]}


# ---------- 1. Through the API ----------


def test_a_coordinator_creates_a_workspace_and_becomes_its_coordinator():
    workspace = diwali()
    assert workspace["name"] == "Diwali Campaign 2026" and workspace["description"] == "Sale links"
    assert roles(workspace) == {MEERA: "coordinator", DEV: "member", VIK: "viewer"}
    assert workspace["my_role"] == "coordinator" and workspace["can_manage"] is True
    assert workspace["people"] == 3 and workspace["coordinators"] == ["Meera Shah"]
    assert one("SELECT added_by FROM workspace_members WHERE user_id = :u", u=DEV) == MEERA


@pytest.mark.parametrize("who", [RIYA, DEV, VIK])
def test_only_coordinators_create_workspaces(who):
    response = create(as_who=who)
    assert response.status_code == 403
    assert response.json()["error"] == "FORBIDDEN_ROLE"
    assert one("SELECT count(*) FROM workspaces") == 0


def test_admins_use_the_admin_console_not_workspaces():
    assert api().get("/workspaces", headers=as_user(RIYA)).status_code == 403


@pytest.mark.parametrize("user_id, role, status, error", [
    (RIYA, "member", 400, "ADMIN_NOT_IN_WORKSPACES"),
    (INA, "member", 409, "USER_NOT_ACTIVE"),          # invited, hasn't accepted
    (DINA, "member", 409, "USER_NOT_ACTIVE"),         # disabled
    (VIK, "member", 400, "ROLE_TOO_HIGH"),            # a company Viewer is only ever a viewer
    (DEV, "coordinator", 400, "ROLE_TOO_HIGH"),       # only admins make coordinators
    (OLGA, "member", 404, "USER_NOT_FOUND"),          # another company: doesn't exist for us
    (999, "member", 404, "USER_NOT_FOUND"),
])
def test_who_can_be_added(user_id, role, status, error):
    response = create(members=[{"user_id": user_id, "role": role}])
    assert (response.status_code, response.json()["error"]) == (status, error)
    assert one("SELECT count(*) FROM workspaces") == 0  # nothing half-made

    workspace = create(name="Second").json()
    response = api().post(f"/workspaces/{workspace['id']}/members", headers=as_user(MEERA), json={"user_id": user_id, "role": role})
    assert (response.status_code, response.json()["error"]) == (status, error)


def test_another_coordinator_can_join_as_a_coordinator():
    workspace = create(members=[{"user_id": KIRAN, "role": "coordinator"}]).json()
    assert roles(workspace) == {MEERA: "coordinator", KIRAN: "coordinator"}
    assert api().get(f"/workspaces/{workspace['id']}", headers=as_user(KIRAN)).json()["can_manage"] is True


@pytest.mark.parametrize("body", [
    {"name": "   "},
    {"name": "x" * 61},
    {"name": "Tab\x07here"},
    {"name": "Fine", "description": "y" * 301},
    {"name": "Fine", "members": [{"user_id": DEV, "role": "owner"}]},
])
def test_bad_input_is_400(body):
    response = api().post("/workspaces", headers=as_user(MEERA), json=body)
    assert response.status_code == 400


def test_names_are_unique_among_live_workspaces():
    first = diwali()
    response = create(name="  diwali   CAMPAIGN 2026 ")
    assert (response.status_code, response.json()["error"]) == (409, "WORKSPACE_NAME_TAKEN")
    # Archiving frees the name …
    assert api().post(f"/workspaces/{first['id']}/archive", headers=as_user(MEERA)).status_code == 200
    second = create()
    assert second.status_code == 201
    # … so the archived one can't come back under it while the new one lives.
    response = api().post(f"/workspaces/{first['id']}/restore", headers=as_user(MEERA))
    assert (response.status_code, response.json()["error"]) == (409, "WORKSPACE_NAME_TAKEN")


def test_members_and_viewers_see_only_their_workspaces():
    mine = diwali()
    create(name="Newsletter")  # Meera's, without Dev or Vik
    for who in (DEV, VIK):
        listed = api().get("/workspaces", headers=as_user(who)).json()
        assert [w["name"] for w in listed["workspaces"]] == ["Diwali Campaign 2026"]
        assert listed["company_workspaces"] is False
        assert listed["workspaces"][0]["my_role"] == ("member" if who == DEV else "viewer")
        assert listed["workspaces"][0]["can_manage"] is False
    other = one("SELECT id FROM workspaces WHERE name = 'Newsletter'")
    response = api().get(f"/workspaces/{other}", headers=as_user(DEV))
    assert (response.status_code, response.json()["error"]) == (404, "WORKSPACE_NOT_FOUND")
    assert api().get(f"/workspaces/{mine['id']}", headers=as_user(DEV)).json()["people"] == 3


def test_coordinators_see_every_workspace_but_manage_only_their_own():
    workspace = diwali()
    listed = api().get("/workspaces", headers=as_user(KIRAN)).json()
    assert listed["company_workspaces"] is True
    assert [(w["name"], w["my_role"], w["can_manage"]) for w in listed["workspaces"]] == [("Diwali Campaign 2026", None, False)]
    for method, path, body in [
        ("post", f"/workspaces/{workspace['id']}/members", {"user_id": KIRAN, "role": "coordinator"}),
        ("patch", f"/workspaces/{workspace['id']}", {"name": "Mine now"}),
        ("post", f"/workspaces/{workspace['id']}/archive", None),
        ("patch", f"/workspaces/{workspace['id']}/members/{DEV}", {"role": "viewer"}),
        ("delete", f"/workspaces/{workspace['id']}/members/{DEV}", None),
        ("post", f"/workspaces/{workspace['id']}/take-over", None),
    ]:
        response = getattr(api(), method)(path, headers=as_user(KIRAN), **({"json": body} if body else {}))
        assert response.status_code in (403, 409), (path, response.text)
    assert roles(api().get(f"/workspaces/{workspace['id']}", headers=as_user(MEERA)).json()) == roles(workspace)


def test_company_b_gets_nothing_of_company_a():
    workspace = diwali()
    assert api().get("/workspaces", headers=as_user(OMAR)).json()["workspaces"] == []
    for method, path, body in [
        ("get", f"/workspaces/{workspace['id']}", None),
        ("post", f"/workspaces/{workspace['id']}/members", {"user_id": OMAR, "role": "coordinator"}),
        ("post", f"/workspaces/{workspace['id']}/take-over", None),
        ("delete", f"/workspaces/{workspace['id']}/members/{DEV}", None),
    ]:
        response = getattr(api(), method)(path, headers=as_user(OMAR), **({"json": body} if body else {}))
        assert (response.status_code, response.json()["error"]) == (404, "WORKSPACE_NOT_FOUND")
    people = api().get("/workspaces/people", headers=as_user(OMAR)).json()["people"]
    assert [p["full_name"] for p in people] == ["Omar Ali"]


def test_changing_and_removing_people():
    workspace = diwali()
    path = f"/workspaces/{workspace['id']}/members"
    assert roles(api().patch(f"{path}/{DEV}", headers=as_user(MEERA), json={"role": "viewer"}).json())[DEV] == "viewer"
    response = api().patch(f"{path}/{VIK}", headers=as_user(MEERA), json={"role": "member"})
    assert (response.status_code, response.json()["error"]) == (400, "ROLE_TOO_HIGH")
    response = api().post(path, headers=as_user(MEERA), json={"user_id": DEV, "role": "member"})
    assert (response.status_code, response.json()["error"]) == (409, "ALREADY_IN_WORKSPACE")
    # Coordinators stay (the design's "Can't remove"), yourself included.
    for method, body in [("patch", {"role": "member"}), ("delete", None)]:
        response = getattr(api(), method)(f"{path}/{MEERA}", headers=as_user(MEERA), **({"json": body} if body else {}))
        assert (response.status_code, response.json()["error"]) == (409, "COORDINATOR_FIXED")
    after = api().delete(f"{path}/{VIK}", headers=as_user(MEERA)).json()
    assert roles(after) == {MEERA: "coordinator", DEV: "viewer"}
    response = api().delete(f"{path}/{VIK}", headers=as_user(MEERA))
    assert (response.status_code, response.json()["error"]) == (404, "NOT_IN_WORKSPACE")


def test_an_archived_workspace_is_read_only_until_restored():
    workspace = diwali()
    archived = api().post(f"/workspaces/{workspace['id']}/archive", headers=as_user(MEERA)).json()
    assert archived["archived_at"] is not None
    assert one("SELECT archived_by FROM workspaces") == MEERA
    response = api().post(f"/workspaces/{workspace['id']}/members", headers=as_user(MEERA), json={"user_id": KIRAN, "role": "member"})
    assert (response.status_code, response.json()["error"]) == (409, "WORKSPACE_ARCHIVED")
    assert api().get("/workspaces", headers=as_user(DEV)).json()["workspaces"][0]["archived_at"] is not None  # still listed
    assert api().post(f"/workspaces/{workspace['id']}/restore", headers=as_user(MEERA)).json()["archived_at"] is None


def test_editing_name_and_description():
    workspace = diwali()
    create(name="Newsletter")
    path = f"/workspaces/{workspace['id']}"
    response = api().patch(path, headers=as_user(MEERA), json={"name": "newsletter"})
    assert (response.status_code, response.json()["error"]) == (409, "WORKSPACE_NAME_TAKEN")
    edited = api().patch(path, headers=as_user(MEERA), json={"name": "Diwali 26", "description": ""}).json()
    assert (edited["name"], edited["description"]) == ("Diwali 26", None)


def test_an_admin_lowering_a_company_role_lowers_workspace_roles_and_kiran_can_take_over():
    workspace = diwali()
    assert api().post(f"/users/{MEERA}/role", headers=as_user(RIYA), json={"role": "viewer"}).status_code == 200
    assert one("SELECT role FROM workspace_members WHERE user_id = :u", u=MEERA) == "viewer"
    assert one("SELECT role FROM workspace_members WHERE user_id = :u", u=DEV) == "member"  # others untouched
    seen = api().get("/workspaces", headers=as_user(KIRAN)).json()["workspaces"][0]
    assert (seen["coordinators"], seen["can_take_over"]) == ([], True)
    taken = api().post(f"/workspaces/{workspace['id']}/take-over", headers=as_user(KIRAN)).json()
    assert roles(taken)[KIRAN] == "coordinator" and taken["can_manage"] is True
    response = api().post(f"/workspaces/{workspace['id']}/take-over", headers=as_user(KIRAN))
    assert (response.status_code, response.json()["error"]) == (409, "WORKSPACE_HAS_COORDINATOR")


def test_the_people_list_explains_who_can_be_picked():
    people = {p["full_name"]: p for p in api().get("/workspaces/people", headers=as_user(MEERA)).json()["people"]}
    assert "Riya Kapoor" not in people and "Olga Ortiz" not in people  # admins, other companies
    assert people["Ina Lal"]["status"] == "invited" and people["Dina Bose"]["status"] == "disabled"
    assert people["Vik Rao"]["role_choices"] == ["viewer"]
    assert people["Dev Mehta"]["role_choices"] == ["member", "viewer"]
    assert people["Meera Shah"]["you"] is True
    assert api().get("/workspaces/people", headers=as_user(DEV)).status_code == 403


# ---------- 2. Postgres by itself (plain SQL as snip_app) ----------


def as_person(user_id: int, role: str):
    return {"company": 1, "user": user_id, "role": role}


def test_rls_members_see_only_their_workspaces_coordinators_see_all():
    workspace = diwali()["id"]
    create(name="Newsletter")
    assert as_app("SELECT id FROM workspaces", **as_person(DEV, "member")) == [(workspace,)]
    assert len(as_app("SELECT id FROM workspaces", **as_person(KIRAN, "coordinator"))) == 2
    assert as_app("SELECT id FROM workspaces", **as_person(RIYA, "admin")) == []
    assert as_app("SELECT id FROM workspaces", company=2, role=SYSTEM) == []


def test_rls_only_a_coordinator_creates_and_only_as_themself():
    insert = "INSERT INTO workspaces(name, created_by) VALUES ('X', :by)"
    with pytest.raises(Exception, match="row-level security"):
        as_app(insert, **as_person(DEV, "member"), by=DEV)
    with pytest.raises(Exception, match="row-level security"):
        as_app(insert, **as_person(KIRAN, "coordinator"), by=MEERA)  # in someone else's name
    assert as_app(insert, **as_person(KIRAN, "coordinator"), by=KIRAN) == 1


def test_rls_a_coordinator_cant_change_a_workspace_they_dont_run():
    workspace = diwali()["id"]
    kiran = as_person(KIRAN, "coordinator")
    assert as_app("UPDATE workspaces SET name = 'Mine' WHERE id = :w", **kiran, w=workspace) == 0
    assert as_app("DELETE FROM workspace_members WHERE workspace_id = :w", **kiran, w=workspace) == 0
    assert as_app("UPDATE workspace_members SET role = 'viewer' WHERE workspace_id = :w", **kiran, w=workspace) == 0
    with pytest.raises(Exception, match="row-level security"):  # can't add themself while it has a coordinator
        as_app("INSERT INTO workspace_members(workspace_id, user_id, role) VALUES (:w, :u, 'coordinator')", **kiran, w=workspace, u=KIRAN)
    with pytest.raises(Exception, match="row-level security"):  # a member of it can't add people either
        as_app("INSERT INTO workspace_members(workspace_id, user_id, role) VALUES (:w, :u, 'viewer')",
               **as_person(DEV, "member"), w=workspace, u=KIRAN)
    assert roles(api().get(f"/workspaces/{workspace}", headers=as_user(MEERA)).json()) == {MEERA: "coordinator", DEV: "member", VIK: "viewer"}


@pytest.mark.parametrize("user_id, role", [(VIK, "member"), (DEV, "coordinator"), (RIYA, "viewer")])
def test_rls_a_workspace_role_never_exceeds_the_company_role(user_id, role):
    workspace = create(name="W").json()["id"]
    with pytest.raises(Exception, match="row-level security"):
        as_app("INSERT INTO workspace_members(workspace_id, user_id, role) VALUES (:w, :u, :r)",
               **as_person(MEERA, "coordinator"), w=workspace, u=user_id, r=role)


def test_rls_nobody_deletes_a_workspace_except_the_system():
    workspace = diwali()["id"]
    assert as_app("DELETE FROM workspaces WHERE id = :w", **as_person(MEERA, "coordinator"), w=workspace) == 0
    assert one("SELECT count(*) FROM workspaces") == 1
