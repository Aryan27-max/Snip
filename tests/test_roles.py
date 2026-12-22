"""Phase 1: the roles are Admin, Coordinator, Member and Viewer, and the permission matrix decides access.

    migration 0006      maintainer → coordinator, user → member (ids unchanged), and back on downgrade
    /rbac areas         each role opens its own area and the ones below it
    matrix              routes refuse with 403 what the role can't do; old role names are refused
    frontend copy       frontend/src/lib/permissions.ts must match middleware/permissions.py exactly
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import api, as_user, sql
from middleware.permissions import INVITABLE_ROLES, MATRIX, ROLES, Action, can

ROOT = Path(__file__).resolve().parent.parent
RIYA_ADMIN, MEERA_COORDINATOR, DEV_MEMBER = 1, 2, 3
VERA_VIEWER = 6  # added by add_viewer() below


def add_viewer() -> int:
    sql("INSERT INTO users(id, company_id, role_id, full_name, email, is_active) "
        "VALUES (6, 1, 4, 'Vera Nair', 'vera@sniptest.in', true)")
    return VERA_VIEWER


def role_names() -> list[tuple[int, str]]:
    return [tuple(row) for row in sql("SELECT id, name FROM roles ORDER BY id")]


def alembic(*args: str) -> None:
    done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=os.environ, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# ---------- Migration 0006 ----------
def test_roles_are_the_four_from_the_prd():
    assert role_names() == [(1, "admin"), (2, "coordinator"), (3, "member"), (4, "viewer")]
    assert ROLES == ("admin", "coordinator", "member", "viewer")


def test_migration_0006_renames_back_and_forth_keeping_ids():
    try:
        alembic("downgrade", "0005")
        assert role_names() == [(1, "admin"), (2, "maintainer"), (3, "user"), (4, "viewer")]
        # People keep their role id, so their access is unchanged across the rename.
        assert sql("SELECT role_id FROM users WHERE id = :id", id=MEERA_COORDINATOR)[0][0] == 2
    finally:
        alembic("upgrade", "head")  # always leave the test database migrated
    assert role_names() == [(1, "admin"), (2, "coordinator"), (3, "member"), (4, "viewer")]


# ---------- The role test areas ----------
AREAS = {  # area → roles that may open it (higher roles open lower areas)
    "admin": {"admin"},
    "coordinator": {"admin", "coordinator"},
    "member": {"admin", "coordinator", "member"},
    "viewer": {"admin", "coordinator", "member", "viewer"},
}
PEOPLE = {"admin": RIYA_ADMIN, "coordinator": MEERA_COORDINATOR, "member": DEV_MEMBER, "viewer": VERA_VIEWER}


@pytest.mark.parametrize("role", list(PEOPLE))
@pytest.mark.parametrize("area", list(AREAS))
def test_each_role_opens_exactly_its_areas(role, area):
    add_viewer()
    response = api().get(f"/rbac/{area}", headers=as_user(PEOPLE[role]))
    if role in AREAS[area]:
        assert response.status_code == 200, response.text
        assert f"{area} area" in response.json()["message"]
    else:
        assert response.status_code == 403
        assert response.json()["error"] == "FORBIDDEN_ROLE"


@pytest.mark.parametrize("old", ["maintainer", "user"])
def test_old_area_addresses_are_gone(old):
    assert api().get(f"/rbac/{old}", headers=as_user(RIYA_ADMIN)).status_code == 404


# ---------- Routes follow the matrix ----------
@pytest.mark.parametrize("role", list(PEOPLE))
def test_only_admins_manage_users(role):
    add_viewer()
    people = api().get("/users", headers=as_user(PEOPLE[role]))
    invite = api().post("/invites", headers=as_user(PEOPLE[role]),
                        json={"full_name": "New Person", "email": "new.person@sniptest.in", "role": "viewer"})
    if role == "admin":
        assert people.status_code == 200
    else:
        assert people.status_code == 403 and people.json()["error"] == "FORBIDDEN_ROLE"
        assert invite.status_code == 403 and invite.json()["error"] == "FORBIDDEN_ROLE"
        assert sql("SELECT count(*) FROM users WHERE email = 'new.person@sniptest.in'")[0][0] == 0


@pytest.mark.parametrize("role", list(PEOPLE))
def test_snip_cloud_is_for_admins_and_coordinators(role):
    add_viewer()
    response = api().get("/cloud/projects", headers=as_user(PEOPLE[role]))
    assert response.status_code == (200 if role in {"admin", "coordinator"} else 403)


@pytest.mark.parametrize("role", ["maintainer", "user", "admin", "superuser"])
def test_an_invite_can_only_give_coordinator_member_or_viewer(role):
    response = api().post("/invites", headers=as_user(RIYA_ADMIN),
                          json={"full_name": "New Person", "email": "new.person@sniptest.in", "role": role})
    assert response.status_code == 400  # the app answers every bad body with 400 VALIDATION_ERROR
    assert response.json()["error"] == "VALIDATION_ERROR" and response.json()["message"].startswith("role:")
    assert sql("SELECT count(*) FROM users WHERE email = 'new.person@sniptest.in'")[0][0] == 0


# ---------- The matrix itself ----------
def test_matrix_matches_the_prd_table():
    rows = {action: set(roles) for action, roles in MATRIX.items()}
    assert rows[Action.MANAGE_USERS] == {"admin"}
    assert rows[Action.CREATE_WORKSPACE] == rows[Action.MANAGE_WORKSPACE_PEOPLE] == {"coordinator"}
    assert rows[Action.CREATE_LINK] == {"coordinator", "member"}
    assert rows[Action.EDIT_ANY_LINK] == rows[Action.SHORT_ALIAS] == rows[Action.SHARE_ANY_LINK] == {"coordinator"}
    assert rows[Action.SEE_LINKS] == rows[Action.SEE_STATS] == rows[Action.SEE_WORKSPACES] == {"coordinator", "member", "viewer"}
    assert rows[Action.MAKE_REPORTS] == {"coordinator", "member", "viewer"}  # "✓ what they can see" (Phase 21)
    assert rows[Action.SEE_SYSTEM_HEALTH] == {"admin"}  # and only the company that runs Snip (Phase 22)
    read_only = {Action.SEE_LINKS, Action.SEE_STATS, Action.SEE_WORKSPACES, Action.MAKE_REPORTS}  # a report changes no data
    assert all("viewer" not in roles for action, roles in rows.items() if action not in read_only)
    assert INVITABLE_ROLES == ("coordinator", "member", "viewer")


def test_an_unknown_role_can_do_nothing():
    class Fake:
        class role:
            name = "maintainer"

    assert not any(can(Fake, action) for action in Action)


def test_frontend_matrix_is_the_same_as_the_backend():
    source = (ROOT / "frontend/src/lib/permissions.ts").read_text()
    block = re.search(r"export const MATRIX = \{(.*?)\} as const", source, re.S).group(1)
    frontend = {name: set(re.findall(r'"(\w+)"', roles)) for name, roles in re.findall(r"(\w+): \[([^\]]*)\]", block)}
    backend = {action.value: set(roles) for action, roles in MATRIX.items()}
    assert frontend == backend
    assert re.findall(r'"(\w+)"', re.search(r"export const ROLES[^=]*= \[([^\]]*)\]", source).group(1)) == list(ROLES)
    assert re.findall(r'"(\w+)"', re.search(r"export const INVITABLE_ROLES = \[([^\]]*)\]", source).group(1)) == list(INVITABLE_ROLES)
