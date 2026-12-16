"""Row-level security (PRD v1.1 FR-T4, "Isolation", AC5/AC6) and the app's own database role.

1. The role snip_app: what the API and the worker connect as. Not a superuser, can't bypass RLS, can't
   create anything; it may only read and write the app's tables. (Migrations still run as the owner.)
   The migration makes it without a password (NOLOGIN); `python -m database.app_role` gives it one.

2. company_id on every table with company data. Child tables get it too (sessions, codes, links, Snip
   Cloud rows), filled in from the current context by default, and a composite foreign key
   (user_id, company_id) → users(id, company_id) makes it impossible to disagree with the user's company.

3. Context functions: snip_company(), snip_user(), snip_role() read the settings database/tenant.py puts
   on each transaction. snip_find(kind, secret) and snip_company_ids() are the only ways around the
   policies, and return ids only.

4. Policies, all FORCEd (they apply to the table owner too):

   table                         read                          write
   companies                     your company                  admin/system change; system adds/removes
   users                         your company                  yourself, or admin/system
   sessions, login_otps,         your own rows, or             your own rows, or admin/system
   magic_links, oauth_codes,     admin/system
   oauth_consents
   oauth_clients,                your company                  admin/coordinator/system (Snip Cloud)
   oauth_redirect_uris,
   project_members
   roles, rate_limits            no RLS: not company data (roles is read-only for the app)

Run:   alembic upgrade head
Undo:  alembic downgrade 0010   (the role stays: it may have rights in other databases)
"""

from alembic import op

revision = "0011"
down_revision = "0010"

APP_ROLE = "snip_app"

# Tables that get a company_id now, and where it comes from.
CHILDREN = {
    "sessions": ("users", "user_id"),
    "login_otps": ("users", "user_id"),
    "magic_links": ("users", "user_id"),
    "oauth_redirect_uris": ("oauth_clients", "oauth_client_id"),
    "project_members": ("oauth_clients", "oauth_client_id"),
    "oauth_codes": ("oauth_clients", "oauth_client_id"),
    "oauth_consents": ("oauth_clients", "oauth_client_id"),
}
# The composite foreign keys: (column, company_id) → parent(id, company_id).
SAME_COMPANY = [
    ("sessions", "user_id", "users"),
    ("login_otps", "user_id", "users"),
    ("magic_links", "user_id", "users"),
    ("oauth_redirect_uris", "oauth_client_id", "oauth_clients"),
    ("project_members", "oauth_client_id", "oauth_clients"),
    ("project_members", "user_id", "users"),
    ("oauth_codes", "oauth_client_id", "oauth_clients"),
    ("oauth_codes", "user_id", "users"),
    ("oauth_consents", "oauth_client_id", "oauth_clients"),
    ("oauth_consents", "user_id", "users"),
]

COMPANY = "company_id = snip_company()"
MANAGERS = "snip_role() IN ('admin', 'system')"
OWN = f"(user_id = snip_user() OR {MANAGERS})"
CLOUD = "snip_role() IN ('admin', 'coordinator', 'system')"
PERSONAL = ["sessions", "login_otps", "magic_links", "oauth_codes", "oauth_consents"]
CLOUD_TABLES = ["oauth_clients", "oauth_redirect_uris", "project_members"]

# table → [(policy name, command, USING, WITH CHECK)]
POLICIES = {
    "companies": [
        ("read", "SELECT", "id = snip_company()", None),
        ("add", "INSERT", None, "id = snip_company() AND snip_role() = 'system'"),
        ("change", "UPDATE", f"id = snip_company() AND {MANAGERS}", "id = snip_company()"),
        ("remove", "DELETE", "id = snip_company() AND snip_role() = 'system'", None),
    ],
    "users": [
        ("read", "SELECT", COMPANY, None),
        ("add", "INSERT", None, f"{COMPANY} AND {MANAGERS}"),
        ("change", "UPDATE", f"{COMPANY} AND (id = snip_user() OR {MANAGERS})", COMPANY),
        ("remove", "DELETE", f"{COMPANY} AND {MANAGERS}", None),
    ],
    **{table: [("own", "ALL", f"{COMPANY} AND {OWN}", f"{COMPANY} AND {OWN}")] for table in PERSONAL},
    **{table: [("read", "SELECT", COMPANY, None), ("manage", "ALL", f"{COMPANY} AND {CLOUD}", f"{COMPANY} AND {CLOUD}")]
       for table in CLOUD_TABLES},
}


FUNCTIONS = [  # one statement each (asyncpg runs one at a time)
    """CREATE FUNCTION snip_company() RETURNS integer LANGUAGE sql STABLE
        AS $$ SELECT NULLIF(current_setting('snip.company_id', true), '')::integer $$""",
    """CREATE FUNCTION snip_user() RETURNS integer LANGUAGE sql STABLE
        AS $$ SELECT NULLIF(current_setting('snip.user_id', true), '')::integer $$""",
    """CREATE FUNCTION snip_role() RETURNS text LANGUAGE sql STABLE
        AS $$ SELECT NULLIF(current_setting('snip.role', true), '') $$""",
    # Which company (and person) own this secret? Ids only. Runs with the owner's rights, past the policies.
    """CREATE FUNCTION snip_find(kind text, value text) RETURNS TABLE(company_id integer, user_id integer)
        LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    #variable_conflict use_column
    BEGIN
        CASE kind
            WHEN 'email'        THEN RETURN QUERY SELECT u.company_id, u.id FROM users u WHERE u.email = value;
            WHEN 'google'       THEN RETURN QUERY SELECT u.company_id, u.id FROM users u WHERE u.google_sub = value;
            WHEN 'session'      THEN RETURN QUERY SELECT s.company_id, s.user_id FROM sessions s WHERE s.token_hash = value;
            WHEN 'link'         THEN RETURN QUERY SELECT m.company_id, m.user_id FROM magic_links m WHERE m.token_hash = value;
            WHEN 'oauth_code'   THEN RETURN QUERY SELECT o.company_id, o.user_id FROM oauth_codes o WHERE o.code_hash = value;
            WHEN 'client'       THEN RETURN QUERY SELECT c.company_id, NULL::integer FROM oauth_clients c WHERE c.client_id = value;
            WHEN 'domain'       THEN RETURN QUERY SELECT c.id, NULL::integer FROM companies c WHERE c.domain = value;
            WHEN 'company_name' THEN RETURN QUERY SELECT c.id, NULL::integer FROM companies c WHERE lower(c.name) = lower(value);
            ELSE RAISE EXCEPTION 'snip_find: unknown kind %', kind;
        END CASE;
    END $$""",
    # For the clean-up job, which visits every company in turn.
    """CREATE FUNCTION snip_company_ids() RETURNS SETOF integer
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT id FROM companies ORDER BY id $$""",
    "REVOKE ALL ON FUNCTION snip_find(text, text), snip_company_ids() FROM PUBLIC",
]


def upgrade():
    # ---------- 1. The app's role ----------
    op.execute(f"""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
            END IF;
        END $$;
    """)

    # ---------- 2. company_id everywhere ----------
    op.execute("ALTER TABLE users ADD CONSTRAINT users_id_company_key UNIQUE (id, company_id)")
    op.execute("ALTER TABLE oauth_clients ADD CONSTRAINT oauth_clients_id_company_key UNIQUE (id, company_id)")
    op.execute("CREATE INDEX IF NOT EXISTS users_company_id_idx ON users (company_id)")
    for statement in FUNCTIONS:  # snip_company() is the new columns' default
        op.execute(statement)
    for table, (parent, column) in CHILDREN.items():
        op.execute(f"ALTER TABLE {table} ADD COLUMN company_id integer")
        op.execute(f"UPDATE {table} t SET company_id = p.company_id FROM {parent} p WHERE p.id = t.{column}")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN company_id SET NOT NULL, ALTER COLUMN company_id SET DEFAULT snip_company()")
    for table, column, parent in SAME_COMPANY:
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_{column}_same_company "
            f"FOREIGN KEY ({column}, company_id) REFERENCES {parent} (id, company_id) ON DELETE CASCADE"
        )

    # ---------- 3. What snip_app may touch ----------
    op.execute(f"DO $$ BEGIN EXECUTE format('GRANT CONNECT ON DATABASE %I TO {APP_ROLE}', current_database()); END $$;")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT ON roles TO {APP_ROLE}")
    for table in [*POLICIES, "rate_limits"]:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION snip_find(text, text), snip_company_ids() TO {APP_ROLE}")

    # ---------- 4. The policies ----------
    for table, policies in POLICIES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        for name, command, using, check in policies:
            sql = f"CREATE POLICY {table}_{name} ON {table} FOR {command} TO {APP_ROLE}"
            if using:
                sql += f" USING ({using})"
            if check:
                sql += f" WITH CHECK ({check})"
            op.execute(sql)


def downgrade():
    for table, policies in POLICIES.items():
        for name, *_ in policies:
            op.execute(f"DROP POLICY {table}_{name} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON SCHEMA public FROM {APP_ROLE}")
    op.execute(f"DO $$ BEGIN EXECUTE format('REVOKE ALL ON DATABASE %I FROM {APP_ROLE}', current_database()); END $$;")

    for table, column, _ in SAME_COMPANY:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {table}_{column}_same_company")
    for table in CHILDREN:
        op.execute(f"ALTER TABLE {table} DROP COLUMN company_id")
    op.execute("DROP FUNCTION snip_company_ids(), snip_find(text, text), snip_role(), snip_user(), snip_company()")
    op.execute("DROP INDEX IF EXISTS users_company_id_idx")
    op.execute("ALTER TABLE oauth_clients DROP CONSTRAINT oauth_clients_id_company_key")
    op.execute("ALTER TABLE users DROP CONSTRAINT users_id_company_key")
