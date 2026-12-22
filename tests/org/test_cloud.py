"""Phase 2: Snip Cloud, /cloud/projects. Who may use it, what it accepts, and that one company can never
see or change another company's projects."""

import pytest

from helpers import OTHER_SECRET, XYZ, XYZ_SECRET, api, authorize_request, as_user, get_code, one, sha256, signed_in, sql, swap

RIYA, MEERA, DEV, OLGA = 1, 2, 3, 4  # admin, coordinator, member (all Snip Test Co), admin of Other Co
NEW = {"name": "Shop", "redirect_uri": "https://shop.example.com/login/snip", "member": {"email": "riya@sniptest.in", "role": "admin"}}


# ---------- Who may use Snip Cloud ----------
def test_needs_a_token():
    assert api().get("/cloud/projects").status_code == 401


def test_plain_users_are_refused():
    response = api().get("/cloud/projects", headers=as_user(DEV))
    assert response.status_code == 403 and response.json()["error"] == "FORBIDDEN_ROLE"


def test_admins_and_coordinators_see_their_company_projects_only():
    for user in (RIYA, MEERA):
        projects = api().get("/cloud/projects", headers=as_user(user)).json()["projects"]
        assert [p["name"] for p in projects] == ["XYZ"]


# ---------- Making a project ----------
def test_create_shows_the_secret_once_and_stores_only_its_hash():
    response = api().post("/cloud/projects", headers=as_user(MEERA), json=NEW)
    assert response.status_code == 201, response.text
    secret, project = response.json()["client_secret"], response.json()["project"]
    assert project["client_id"].startswith("snip_") and len(project["client_id"]) == 29
    assert len(secret) >= 40
    assert one("SELECT client_secret_hash FROM oauth_clients WHERE name = 'Shop'") == sha256(secret)
    # Reading the project later never shows the secret or its hash again.
    later = api().get(f"/cloud/projects/{project['client_id']}", headers=as_user(MEERA)).text
    assert secret not in later and sha256(secret) not in later and "client_secret" not in later


@pytest.mark.parametrize(
    "address",
    [
        "http://shop.example.com/cb",  # plain http is only allowed for localhost
        "https://shop.example.com/cb#x",  # fragments are not allowed
        "https://me@shop.example.com/cb",  # a user name in the address can fool people
        "shop.example.com/cb",  # no scheme
        "javascript:alert(1)",
        "ftp://shop.example.com/cb",
        "https://" + "a" * 500 + ".com",  # too long
    ],
)
def test_unsafe_redirect_addresses_are_refused(address):
    response = api().post("/cloud/projects", headers=as_user(RIYA), json={**NEW, "redirect_uri": address})
    assert response.status_code == 400 and response.json()["error"] == "VALIDATION_ERROR"


def test_localhost_over_http_is_fine_for_development():
    response = api().post("/cloud/projects", headers=as_user(RIYA), json={**NEW, "redirect_uri": "http://localhost:4000/cb"})
    assert response.status_code == 201


@pytest.mark.parametrize(
    "email",
    ["ghost@sniptest.in", "olga@otherco.in", "riya@gmail.com", "ina@sniptest.in"],
    ids=["unknown", "another company", "personal email", "inactive"],
)
def test_first_member_must_be_an_active_colleague(email):
    response = api().post("/cloud/projects", headers=as_user(RIYA), json={**NEW, "member": {"email": email, "role": "admin"}})
    assert response.status_code == 404 and response.json()["error"] == "USER_NOT_FOUND"
    assert one("SELECT count(*) FROM oauth_clients WHERE name = 'Shop'") == 0  # nothing half-saved


def test_member_tag_must_be_admin_or_viewer():
    response = api().post("/cloud/projects", headers=as_user(RIYA), json={**NEW, "member": {"email": "riya@sniptest.in", "role": "owner"}})
    assert response.status_code == 400


def test_project_names_are_unique_in_a_company_whatever_the_case():
    response = api().post("/cloud/projects", headers=as_user(RIYA), json={**NEW, "name": "xyz"})
    assert response.status_code == 409 and response.json()["error"] == "PROJECT_EXISTS"


# ---------- One company can't touch another's projects ----------
@pytest.mark.parametrize(
    "method, path, body",
    [
        ("get", f"/cloud/projects/{XYZ}", None),
        ("delete", f"/cloud/projects/{XYZ}", None),
        ("post", f"/cloud/projects/{XYZ}/secret", None),
        ("post", f"/cloud/projects/{XYZ}/redirect-uris", {"uri": "https://evil.example.com/cb"}),
        ("delete", f"/cloud/projects/{XYZ}/redirect-uris/1", None),
        ("post", f"/cloud/projects/{XYZ}/members", {"email": "olga@otherco.in", "role": "admin"}),
        ("delete", f"/cloud/projects/{XYZ}/members/1", None),
    ],
)
def test_another_companys_admin_gets_not_found(method, path, body):
    response = getattr(api(), method)(path, headers=as_user(OLGA), **({"json": body} if body else {}))
    assert response.status_code == 404 and response.json()["error"] == "PROJECT_NOT_FOUND"
    # XYZ is exactly as it was.
    assert one("SELECT client_secret_hash FROM oauth_clients WHERE client_id = :c", c=XYZ) == sha256(XYZ_SECRET)
    assert one("SELECT count(*) FROM oauth_redirect_uris WHERE oauth_client_id = 1") == 2
    assert one("SELECT count(*) FROM project_members WHERE oauth_client_id = 1") == 2


# ---------- Redirect addresses and members ----------
def test_redirect_addresses_add_remove_and_keep_at_least_one():
    path = f"/cloud/projects/{XYZ}/redirect-uris"
    assert api().post(path, headers=as_user(RIYA), json={"uri": "https://xyz.example.com/cb"}).status_code == 201
    response = api().post(path, headers=as_user(RIYA), json={"uri": "https://xyz.example.com/cb"})
    assert response.status_code == 409 and response.json()["error"] == "REDIRECT_URI_EXISTS"
    ids = [row[0] for row in sql("SELECT id FROM oauth_redirect_uris WHERE oauth_client_id = 1 ORDER BY id")]
    for uri_id in ids[:-1]:
        assert api().delete(f"{path}/{uri_id}", headers=as_user(RIYA)).status_code == 200
    response = api().delete(f"{path}/{ids[-1]}", headers=as_user(RIYA))
    assert response.status_code == 400 and response.json()["error"] == "LAST_REDIRECT_URI"
    assert api().delete(f"{path}/99999", headers=as_user(RIYA)).status_code == 404


def test_members_add_and_remove():
    path = f"/cloud/projects/{XYZ}/members"
    response = api().post(path, headers=as_user(MEERA), json={"email": "dev@sniptest.in", "role": "viewer"})
    assert response.status_code == 201 and len(response.json()["project"]["members"]) == 3
    response = api().post(path, headers=as_user(MEERA), json={"email": "dev@sniptest.in", "role": "admin"})
    assert response.status_code == 409 and response.json()["error"] == "ALREADY_MEMBER"
    member_id = one("SELECT id FROM project_members WHERE user_id = 3")
    assert api().delete(f"{path}/{member_id}", headers=as_user(MEERA)).status_code == 200
    assert api().delete(f"{path}/{member_id}", headers=as_user(MEERA)).status_code == 404


def test_new_secret_stops_the_old_one_at_the_token_endpoint():
    riya = signed_in("riya@sniptest.in")
    code, verifier = get_code(riya)
    response = api().post(f"/cloud/projects/{XYZ}/secret", headers=as_user(RIYA))
    new_secret = response.json()["client_secret"]
    assert response.status_code == 200 and new_secret != XYZ_SECRET
    assert swap(code, verifier, secret=XYZ_SECRET).status_code == 401  # the old one: invalid_client
    assert swap(code, verifier, secret=new_secret).status_code == 200


def test_deleting_a_project_removes_everything_it_owns():
    riya = signed_in("riya@sniptest.in")
    get_code(riya)  # leaves a code and a consent behind
    assert api().delete(f"/cloud/projects/{XYZ}", headers=as_user(RIYA)).status_code == 200
    left = one("SELECT (SELECT count(*) FROM oauth_redirect_uris) + (SELECT count(*) FROM project_members) "
               "+ (SELECT count(*) FROM oauth_codes) + (SELECT count(*) FROM oauth_consents) FROM oauth_clients WHERE id = 2")
    assert left == 2  # only Other's address and member are left
    params, _ = authorize_request()
    assert api().get("/oauth/authorize/check", params=params).json()["error"] == "OAUTH_CLIENT_INVALID"


def test_other_projects_secret_does_not_open_xyz():
    riya = signed_in("riya@sniptest.in")
    code, verifier = get_code(riya)
    assert swap(code, verifier, secret=OTHER_SECRET).status_code == 401
