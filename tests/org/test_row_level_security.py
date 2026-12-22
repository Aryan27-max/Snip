"""Phase 6: row-level security (PRD v1.1 FR-T4, "Isolation", AC5, AC6).

The PRD wants each layer proven on its own. The API tests elsewhere prove the 403s; here:
  1. the database layer by itself: plain SQL run as snip_app, with no app code in between, as if the
     API had a bug and forgot a WHERE clause;
  2. the role and the tables are set up so nothing can get around it;
  3. end to end, a user of company B gets zero rows of company A from every list endpoint (AC6).

The seeded world (tests/helpers.py): company 1 Snip Test Co (1 Riya admin, 2 Meera coordinator,
3 Dev member, 5 Ina invited) and company 2 Other Co (4 Olga admin). Projects: 1 XYZ (company 1), 2 Other.
"""

import asyncio
import secrets

import pytest
from sqlalchemy import text

import database.db as db
from database.tenant import SYSTEM, use_context
from helpers import XYZ, api, as_app, as_user, one, sha256, sql

RIYA, MEERA, DEV, OLGA, INA = 1, 2, 3, 4, 5
COMPANY_A, COMPANY_B = 1, 2

TENANT_TABLES = ["users", "sessions", "login_otps", "magic_links", "oauth_clients", "oauth_redirect_uris",
                 "project_members", "oauth_codes", "oauth_consents", "workspaces", "workspace_members", "links", "link_events",
                 "clicks", "link_shares", "link_alerts", "processed_events", "email_log", "idempotency_keys",
                 "outbox", "notifications", "notification_prefs", "audit_log", "report_schedules", "reports"]


def count(table: str, **context) -> int:
    return as_app(f"SELECT count(*) FROM {table}", **context)[0][0]


@pytest.fixture
def both_companies_have_rows():
    """Personal rows in both companies, so every table has something to hide."""
    for user, company in [(RIYA, 1), (DEV, 1), (OLGA, 2)]:
        sql("INSERT INTO sessions(user_id, company_id, token_hash, signed_in_with, expires_at) "
            "VALUES (:u, :c, :h, 'password', now() + interval '1 hour')", u=user, c=company, h=sha256(secrets.token_hex()))
        sql("INSERT INTO login_otps(user_id, company_id, purpose, code_hash, attempts, created_at, expires_at) "
            "VALUES (:u, :c, 'signin', :h, 0, now(), now() + interval '10 minutes')", u=user, c=company, h=sha256(secrets.token_hex()))
        sql("INSERT INTO magic_links(user_id, company_id, purpose, token_hash, created_at, expires_at) "
            "VALUES (:u, :c, 'reset', :h, now(), now() + interval '30 minutes')", u=user, c=company, h=sha256(secrets.token_hex()))
    for client, user, company in [(1, RIYA, 1), (2, OLGA, 2)]:
        sql("INSERT INTO oauth_codes(oauth_client_id, user_id, company_id, code_hash, redirect_uri, code_challenge, nonce, created_at, expires_at) "
            "VALUES (:k, :u, :c, :h, 'u', 'c', 'n', now(), now() + interval '1 minute')", k=client, u=user, c=company, h=sha256(secrets.token_hex()))
        sql("INSERT INTO oauth_consents(oauth_client_id, user_id, company_id) VALUES (:k, :u, :c)", k=client, u=user, c=company)
    for user, company in [(RIYA, 1), (OLGA, 2)]:  # the owner may insert any shape: this is only about who sees it
        workspace = sql("INSERT INTO workspaces(company_id, name, created_by) VALUES (:c, 'W', :u) RETURNING id", c=company, u=user)[0][0]
        sql("INSERT INTO workspace_members(workspace_id, user_id, company_id, role) VALUES (:w, :u, :c, 'coordinator')",
            w=workspace, u=user, c=company)
        link = sql("INSERT INTO links(company_id, workspace_id, owner_id, code, destination) "
                   "VALUES (:c, :w, :u, :code, 'https://example.com') RETURNING id", c=company, w=workspace, u=user, code=f"rls{company}x")[0][0]
        sql("INSERT INTO link_events(company_id, link_id, user_id, action) VALUES (:c, :l, :u, 'created')", c=company, l=link, u=user)
        sql("INSERT INTO clicks(company_id, link_id, ip_hash) VALUES (:c, :l, :h)", c=company, l=link, h="0" * 32)
        sql("INSERT INTO link_shares(company_id, link_id, user_id, shared_by, expires_at) "
            "VALUES (:c, :l, :u, :u, now() + interval '30 days')", c=company, l=link, u=user)
        sql("INSERT INTO link_alerts(company_id, link_id, window_start) VALUES (:c, :l, now())", c=company, l=link)
        sql("INSERT INTO processed_events(consumer, event_id, company_id) VALUES ('test', :e, :c)",
            e=f"01JFQ3Z8K2V7X9ABCDEFGHJKM{company}", c=company)
        sql("INSERT INTO email_log(event_id, company_id, user_id, template, recipient, status) VALUES (:e, :c, :u, 'otp', 'x@y.in', 'sent')",
            e=f"01JFQ3Z8K2V7X9ABCDEFGHJKN{company}", c=company, u=user)
        sql("INSERT INTO idempotency_keys(user_id, endpoint, key, company_id, request_hash, created_at, expires_at) "
            "VALUES (:u, 'POST /links', 'k', :c, :h, now(), now() + interval '1 day')", u=user, c=company, h="0" * 64)
        sql("INSERT INTO outbox(company_id, event_id, type, exchange, routing_key, created_at) "
            "VALUES (:c, :e, 'link.created', 'snip.events', 'link.created', now())", c=company, e=f"01JFQ3Z8K2V7X9ABCDEFGHJKP{company}")
        sql("INSERT INTO notifications(company_id, user_id, event_id, type, title) VALUES (:c, :u, :e, 'link.shared', 't')",
            c=company, u=user, e=f"01JFQ3Z8K2V7X9ABCDEFGHJKQ{company}")
        sql("INSERT INTO notification_prefs(user_id, event_type, company_id, in_app, email) VALUES (:u, 'link.shared', :c, true, false)",
            u=user, c=company)
        sql("INSERT INTO audit_log(company_id, event_id, event, at) VALUES (:c, :e, 'link.created', now())",
            c=company, e=f"01JFQ3Z8K2V7X9ABCDEFGHJKR{company}")
        sql("INSERT INTO report_schedules(company_id, user_id, format, time_zone, next_run_at) "
            "VALUES (:c, :u, 'pdf', 'UTC', now() + interval '1 day')", c=company, u=user)
        sql("INSERT INTO reports(company_id, requested_by, kind, format, starts_on, ends_on) "
            "VALUES (:c, :u, 'clicks', 'pdf', current_date, current_date)", c=company, u=user)


# ---------- 1. The database by itself ----------


@pytest.mark.parametrize("table", ["companies", *TENANT_TABLES])
def test_with_no_context_every_tenant_table_looks_empty(both_companies_have_rows, table):
    assert one(f"SELECT count(*) FROM {table}") > 0  # the owner sees rows …
    assert count(table) == 0  # … snip_app, told nothing, sees none (a forgotten set_tenant fails safe)


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_company_b_sees_zero_rows_of_company_a_even_with_no_where_clause(both_companies_have_rows, table):
    assert one(f"SELECT count(*) FROM {table} WHERE company_id = 1") > 0
    seen = as_app(f"SELECT DISTINCT company_id FROM {table}", company=COMPANY_B, role=SYSTEM)  # the most it could see
    assert [row[0] for row in seen] == [COMPANY_B]


def test_personal_rows_are_yours_unless_you_are_an_admin(both_companies_have_rows):
    for table in ["sessions", "login_otps", "magic_links"]:
        as_dev = as_app(f"SELECT DISTINCT user_id FROM {table}", company=COMPANY_A, user=DEV, role="member")
        assert [row[0] for row in as_dev] == [DEV]  # not Riya's session, code or link
        as_riya = as_app(f"SELECT DISTINCT user_id FROM {table} ORDER BY 1", company=COMPANY_A, user=RIYA, role="admin")
        assert [row[0] for row in as_riya] == [RIYA, DEV]  # an admin sees the company's, still not company B's


def test_ac5_the_same_update_run_directly_in_sql_changes_zero_rows():
    # A member renaming someone else: the API says 403; the database, asked directly, changes nothing.
    changed = as_app("UPDATE users SET full_name = 'Hacked' WHERE id = :id", company=COMPANY_A, user=DEV, role="member", id=MEERA)
    assert changed == 0
    assert as_app("UPDATE users SET full_name = 'Dev M' WHERE id = :id", company=COMPANY_A, user=DEV, role="member", id=DEV) == 1
    # An admin of company A can't touch company B, by id or by a WHERE that matches everyone.
    assert as_app("UPDATE users SET full_name = 'Hacked' WHERE id = :id", company=COMPANY_A, user=RIYA, role="admin", id=OLGA) == 0
    assert as_app("DELETE FROM sessions", company=COMPANY_A, user=RIYA, role="admin") >= 0
    assert one("SELECT full_name FROM users WHERE id = 4") == "Olga Ortiz"


def test_a_row_for_another_company_cant_be_written(both_companies_have_rows):
    # Company A's admin tries to plant a session for company B's Olga.
    with pytest.raises(Exception, match="same_company|row-level security"):
        as_app("INSERT INTO sessions(user_id, token_hash, signed_in_with, expires_at) VALUES (:u, :h, 'password', now())",
               company=COMPANY_A, user=RIYA, role="admin", u=OLGA, h=sha256("x"))
    # … or moves one of its own users into company B.
    with pytest.raises(Exception, match="row-level security"):
        as_app("UPDATE users SET company_id = 2 WHERE id = :id", company=COMPANY_A, user=RIYA, role="admin", id=DEV)
    # Even the owner can't make a row whose company disagrees with its user's (the composite foreign key).
    with pytest.raises(Exception, match="sessions_user_id_same_company"):
        sql("INSERT INTO sessions(user_id, company_id, token_hash, signed_in_with, expires_at) VALUES (1, 2, :h, 'password', now())", h=sha256("y"))


def test_company_id_is_filled_in_from_the_context():
    as_app("INSERT INTO login_otps(user_id, purpose, code_hash, attempts, created_at, expires_at) "
           "VALUES (:u, 'signin', 'h', 0, now(), now())", company=COMPANY_A, user=DEV, role="member", u=DEV)
    assert one("SELECT company_id FROM login_otps WHERE user_id = 3") == COMPANY_A


def test_only_admins_and_system_add_people_and_only_system_adds_companies():
    insert = "INSERT INTO users(company_id, role_id, full_name, email) VALUES (1, 4, 'New', :e)"
    with pytest.raises(Exception, match="row-level security"):
        as_app(insert, company=COMPANY_A, user=MEERA, role="coordinator", e="new1@sniptest.in")
    as_app(insert, company=COMPANY_A, user=RIYA, role="admin", e="new2@sniptest.in")
    with pytest.raises(Exception, match="row-level security"):
        as_app("INSERT INTO companies(id, tenant_id, name, domain) VALUES (99, gen_random_uuid(), 'X', 'x.in')",
               company=99, user=RIYA, role="admin")
    as_app("INSERT INTO companies(id, tenant_id, name, domain) VALUES (99, gen_random_uuid(), 'X', 'x.in')", company=99, role=SYSTEM)


def test_snip_find_answers_with_ids_only():
    assert as_app("SELECT * FROM snip_find('email', 'olga@otherco.in')") == [(COMPANY_B, OLGA)]
    assert as_app("SELECT * FROM snip_find('client', :c)", c=XYZ) == [(COMPANY_A, None)]
    assert as_app("SELECT * FROM snip_find('email', 'nobody@x.in')") == []
    with pytest.raises(Exception, match="unknown kind"):
        as_app("SELECT * FROM snip_find('password_hash', 'x')")


# ---------- 2. Nothing can get around it ----------


def test_snip_app_is_an_ordinary_role():
    row = sql("SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = 'snip_app'")[0]
    assert tuple(row) == (False, False, False, False)


def test_every_table_with_company_data_has_forced_policies():
    tables = {r[0] for r in sql("SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name = 'company_id'")}
    assert tables == set(TENANT_TABLES)  # a new table with company_id must be added to this list (and get policies)
    for table in [*tables, "companies"]:
        enabled, forced = sql("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = :t", t=table)[0]
        assert enabled and forced, table
        assert one("SELECT count(*) FROM pg_policies WHERE tablename = :t", t=table) > 0, table


@pytest.mark.parametrize("statement, error", [
    ("SELECT * FROM alembic_version", "permission denied for table alembic_version"),  # not one of its tables
    ("CREATE TABLE sneaky (id int)", "permission denied for schema public"),           # can't create anything
    ("ALTER TABLE users DISABLE ROW LEVEL SECURITY", "must be owner of table users"),
    ("SELECT set_config('role', (SELECT rolname FROM pg_roles WHERE rolsuper LIMIT 1), false)",
     "permission denied to set role"),                                                  # can't become the owner
    ("UPDATE roles SET name = 'boss' WHERE id = 4", "permission denied for table roles"),  # read-only for the app
])
def test_snip_app_cant(statement, error):
    with pytest.raises(Exception, match=error):
        as_app(statement, company=COMPANY_A, user=RIYA, role="admin")


def test_settings_dont_leak_into_the_next_transaction():
    async def run():
        async with db.SessionLocal() as session:
            await use_context(session, COMPANY_B, OLGA, "admin")
            await session.execute(text("SELECT 1"))
            await session.commit()
            session.info.pop("snip")  # forget the context, as a new request would start
            return (await session.execute(text("SELECT count(*) FROM users"))).scalar()

    assert asyncio.run(run()) == 0


# ---------- 3. End to end: AC6 ----------


@pytest.mark.parametrize("path, key", [
    ("/users", "users"),
    ("/cloud/projects", "projects"),
])
def test_ac6_company_b_gets_zero_rows_of_company_a_from_list_endpoints(path, key):
    rows = api().get(path, headers=as_user(OLGA)).json()[key]
    assert rows, "Olga should see her own company's rows"
    text_of_rows = str(rows)
    assert "sniptest.in" not in text_of_rows and XYZ not in text_of_rows


@pytest.mark.parametrize("method, path", [
    ("post", f"/users/{DEV}/disable"),
    ("post", f"/users/{DEV}/reset-link"),
    ("post", f"/users/{DEV}/role"),
    ("get", f"/cloud/projects/{XYZ}"),
])
def test_company_b_cant_reach_company_a_by_id(method, path):
    response = getattr(api(), method)(path, headers=as_user(OLGA), **({"json": {"role": "viewer"}} if method == "post" else {}))
    assert response.status_code == 404
    assert one("SELECT disabled_at IS NULL AND role_id = 3 FROM users WHERE id = 3")


def test_the_cleanup_job_visits_every_company():
    from services.cleanup import remove_expired

    for user, company in [(DEV, 1), (OLGA, 2)]:
        sql("INSERT INTO sessions(user_id, company_id, token_hash, signed_in_with, expires_at) "
            "VALUES (:u, :c, :h, 'password', now() - interval '1 minute')", u=user, c=company, h=sha256(secrets.token_hex()))
    assert asyncio.run(remove_expired())["sessions"] == 2
    assert one("SELECT count(*) FROM sessions") == 0
