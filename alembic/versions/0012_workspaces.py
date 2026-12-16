"""Workspaces (PRD v1.1 section 07, FR-W1–W3) and who is in them (Option A of section 08).

    workspaces          id, company_id, name, description, created_by, created_at, archived_at, archived_by
    workspace_members   workspace_id, user_id, company_id, role, added_by, added_at

A workspace groups links for one team or campaign (links arrive in Phase 8). Each person in it has a role
there: coordinator, member or viewer. That role can never be higher than their company role, so a company
Viewer is a viewer everywhere, and a Member can be a member or a viewer. Admins run the admin console and
aren't put in workspaces at all.

Who may do what (the API checks it, and these policies check it again):

    see a workspace       every coordinator in the company; anyone else only if they're in it
    create one            a coordinator, who becomes its first coordinator
    rename / archive      its own coordinators
    add / change / remove its own coordinators (a coordinator of a workspace with no coordinator left
    people                may take it over: they add themselves)
    see who's in it       its people, the company's coordinators, and admins (to keep workspace roles
                          within company roles when they change someone's role)

Policies can't look at workspace_members while deciding about workspace_members (Postgres refuses the loop),
so two small SECURITY DEFINER functions answer "what's MY role in this workspace?" and "does it have a
coordinator?". They read only the current person's company.

Run:   alembic upgrade head
Undo:  alembic downgrade 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"

APP_ROLE = "snip_app"

COMPANY = "company_id = snip_company()"
MY_ROLE = "snip_workspace_role({ws})"
RUNS_IT = "(snip_role() = 'coordinator' AND snip_workspace_role({ws}) = 'coordinator')"
# The new row's workspace role fits the person's company role (an admin's rank is 0: nothing fits).
FITS = ("snip_role_rank(role) <= (SELECT snip_role_rank(r.name) FROM users u JOIN roles r ON r.id = u.role_id "
        "WHERE u.id = user_id)")

POLICIES = {
    "workspaces": [
        ("read", "SELECT", f"{COMPANY} AND (snip_role() IN ('coordinator', 'system') OR {MY_ROLE.format(ws='id')} IS NOT NULL)", None),
        ("add", "INSERT", None, f"{COMPANY} AND snip_role() = 'coordinator' AND created_by = snip_user()"),
        ("change", "UPDATE", f"{COMPANY} AND (snip_role() = 'system' OR {RUNS_IT.format(ws='id')})", COMPANY),
        ("remove", "DELETE", f"{COMPANY} AND snip_role() = 'system'", None),
    ],
    "workspace_members": [
        ("read", "SELECT",
         f"{COMPANY} AND (snip_role() IN ('admin', 'coordinator', 'system') OR {MY_ROLE.format(ws='workspace_id')} IS NOT NULL)", None),
        ("add", "INSERT", None,
         f"{COMPANY} AND {FITS} AND (snip_role() = 'system' OR {RUNS_IT.format(ws='workspace_id')} "
         "OR (snip_role() = 'coordinator' AND user_id = snip_user() AND role = 'coordinator' "
         "AND NOT snip_workspace_has_coordinator(workspace_id)))"),
        ("change", "UPDATE", f"{COMPANY} AND (snip_role() IN ('admin', 'system') OR {RUNS_IT.format(ws='workspace_id')})",
         f"{COMPANY} AND {FITS}"),
        ("remove", "DELETE", f"{COMPANY} AND (snip_role() = 'system' OR {RUNS_IT.format(ws='workspace_id')})", None),
    ],
}

FUNCTIONS = [
    # coordinator 3 > member 2 > viewer 1; admin 0 (not a workspace role)
    """CREATE FUNCTION snip_role_rank(role text) RETURNS integer LANGUAGE sql IMMUTABLE
        AS $$ SELECT CASE role WHEN 'coordinator' THEN 3 WHEN 'member' THEN 2 WHEN 'viewer' THEN 1 ELSE 0 END $$""",
    # The current person's role in one workspace of their company, or NULL if they aren't in it.
    """CREATE FUNCTION snip_workspace_role(ws integer) RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT m.role FROM workspace_members m
              WHERE m.workspace_id = ws AND m.user_id = snip_user() AND m.company_id = snip_company() $$""",
    # Does this workspace (of the current company) still have a coordinator?
    """CREATE FUNCTION snip_workspace_has_coordinator(ws integer) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT EXISTS (SELECT 1 FROM workspace_members m
              WHERE m.workspace_id = ws AND m.role = 'coordinator' AND m.company_id = snip_company()) $$""",
    "REVOKE ALL ON FUNCTION snip_workspace_role(integer), snip_workspace_has_coordinator(integer) FROM PUBLIC",
]


def upgrade():
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
                  server_default=sa.text("snip_company()")),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("description", sa.String(300)),
        sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.Column("archived_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.UniqueConstraint("id", "company_id", name="workspaces_id_company_key"),
        sa.CheckConstraint("length(btrim(name)) BETWEEN 1 AND 60", name="workspaces_name_length"),
    )
    # Two live workspaces of one company can't share a name (upper/lower case ignored). Archived ones free it.
    op.execute("CREATE UNIQUE INDEX workspaces_live_name_key ON workspaces (company_id, lower(name)) WHERE archived_at IS NULL")

    op.create_table(
        "workspace_members",
        sa.Column("workspace_id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, primary_key=True),
        sa.Column("company_id", sa.Integer, nullable=False, server_default=sa.text("snip_company()")),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("added_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        # The workspace and the person are both in the row's company (the same idea as migration 0011).
        sa.ForeignKeyConstraint(["workspace_id", "company_id"], ["workspaces.id", "workspaces.company_id"],
                                ondelete="CASCADE", name="workspace_members_workspace_same_company"),
        sa.ForeignKeyConstraint(["user_id", "company_id"], ["users.id", "users.company_id"],
                                ondelete="CASCADE", name="workspace_members_user_same_company"),
        sa.CheckConstraint("role IN ('coordinator', 'member', 'viewer')", name="workspace_members_role_known"),
    )
    op.create_index("workspace_members_user_idx", "workspace_members", ["user_id"])

    for statement in FUNCTIONS:
        op.execute(statement)

    for table in POLICIES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE workspaces_id_seq TO {APP_ROLE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION snip_workspace_role(integer), snip_workspace_has_coordinator(integer) TO {APP_ROLE}")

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
    op.drop_table("workspace_members")  # its policies go with it
    op.drop_table("workspaces")
    op.execute("DROP FUNCTION snip_workspace_has_coordinator(integer), snip_workspace_role(integer), snip_role_rank(text)")
