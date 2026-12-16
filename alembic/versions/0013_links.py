"""Links (PRD v1.1 FR-L1–L5, FR-T5) and their activity history.

    links         id, company_id, workspace_id, owner_id, code, destination, title, tags,
                  created_at, updated_at, updated_by, deleted_at, deleted_by
    link_events   id, company_id, link_id, user_id, action, detail, at      ("every change is logged")

Codes are global across all companies (FR-T5): snip.to/<code> means one link on the whole platform. Two
codes can't differ only in upper/lower case either (no look-alikes). A code never changes (FR-L3): the app's
role may UPDATE only some columns, and code, company and workspace are not among them.

Trash (FR-L5) is deleted_at being set. The worker erases links 30 days after that; nobody can erase one early.

Who may do what (the API checks, and these policies check again). "In the workspace" means a row in
workspace_members; company coordinators also see every workspace's links, read-only unless they coordinate it.

    see a live link        people in its workspace, and company coordinators
    see a link in Trash    its owner, the workspace's coordinators (members see only their own deleted links)
    create                 a coordinator or member of a live workspace, as the owner; a code of 3 characters
                           or fewer only for coordinators (FR-L2)
    edit, trash, restore   the workspace's coordinators: any link; its members: only their own
    erase                  only the clean-up job ("system")
    history (link_events)  the link's owner and the workspace's coordinators; written by whoever made the change

Run:   alembic upgrade head
Undo:  alembic downgrade 0012
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013"
down_revision = "0012"

APP_ROLE = "snip_app"

COMPANY = "company_id = snip_company()"
IN_IT = "snip_workspace_role(workspace_id) IS NOT NULL"
RUNS_IT = "snip_workspace_role(workspace_id) = 'coordinator'"
OWNS_IT = "(owner_id = snip_user() AND snip_workspace_role(workspace_id) = 'member')"
LIVE_WORKSPACE = "EXISTS (SELECT 1 FROM workspaces w WHERE w.id = workspace_id AND w.archived_at IS NULL)"
CAN_SEE = f"(snip_role() IN ('coordinator', 'system') OR {IN_IT})"
# Trash is private: owner and the workspace's coordinators (and the clean-up job).
TRASH_OK = f"(deleted_at IS NULL OR snip_role() = 'system' OR owner_id = snip_user() OR {RUNS_IT})"
CHANGES = f"({RUNS_IT} OR {OWNS_IT})"

POLICIES = {
    "links": [
        ("read", "SELECT", f"{COMPANY} AND {CAN_SEE} AND {TRASH_OK}", None),
        ("add", "INSERT", None,
         f"{COMPANY} AND owner_id = snip_user() AND snip_workspace_role(workspace_id) IN ('coordinator', 'member') "
         f"AND {LIVE_WORKSPACE} AND (length(code) >= 4 OR (snip_role() = 'coordinator' AND {RUNS_IT}))"),
        # A member's change must leave them the owner, so only coordinators can hand a link to someone else.
        ("change", "UPDATE", f"{COMPANY} AND {CHANGES}", f"{COMPANY} AND {CHANGES} AND {LIVE_WORKSPACE}"),
        ("erase", "DELETE", f"{COMPANY} AND snip_role() = 'system'", None),
    ],
    "link_events": [
        ("read", "SELECT",
         f"{COMPANY} AND (snip_role() = 'system' OR EXISTS (SELECT 1 FROM links l WHERE l.id = link_id "
         "AND (l.owner_id = snip_user() OR snip_workspace_role(l.workspace_id) = 'coordinator')))", None),
        ("add", "INSERT", None,
         f"{COMPANY} AND user_id = snip_user() AND EXISTS (SELECT 1 FROM links l WHERE l.id = link_id)"),
    ],
}

# What the app may change on a link. Not code (FR-L3), company_id, workspace_id, created_at.
UPDATABLE = "destination, title, tags, owner_id, updated_at, updated_by, deleted_at, deleted_by"

FUNCTIONS = [
    # Is this code used by ANY company? Codes are global, but each company only sees its own links,
    # so this one question is asked with the owner's rights. It answers true/false, nothing else.
    """CREATE FUNCTION snip_code_taken(wanted text) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT EXISTS (SELECT 1 FROM links WHERE lower(code) = lower(wanted)) $$""",
    "REVOKE ALL ON FUNCTION snip_code_taken(text) FROM PUBLIC",
]


def upgrade():
    op.create_table(
        "links",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("company_id", sa.Integer, nullable=False, server_default=sa.text("snip_company()")),
        sa.Column("workspace_id", sa.Integer, nullable=False),
        sa.Column("owner_id", sa.Integer, nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("destination", sa.String(2048), nullable=False),
        sa.Column("title", sa.String(200)),
        sa.Column("tags", postgresql.ARRAY(sa.String(30)), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("updated_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        # The workspace and the owner belong to the link's company (as in migrations 0011 and 0012).
        sa.ForeignKeyConstraint(["workspace_id", "company_id"], ["workspaces.id", "workspaces.company_id"],
                                ondelete="CASCADE", name="links_workspace_same_company"),
        sa.ForeignKeyConstraint(["owner_id", "company_id"], ["users.id", "users.company_id"],
                                ondelete="CASCADE", name="links_owner_same_company"),
        sa.UniqueConstraint("id", "company_id", name="links_id_company_key"),
        sa.CheckConstraint("code ~ '^[A-Za-z0-9]([A-Za-z0-9-]{0,38}[A-Za-z0-9])?$'", name="links_code_shape"),
        sa.CheckConstraint("destination ~* '^https?://'", name="links_destination_http"),
        sa.CheckConstraint("cardinality(tags) <= 10", name="links_tags_max"),
    )
    # Codes are unique, and so are their lowercase forms (no look-alikes). The redirect (Phase 9) finds
    # /Diwali-Mix through the lower(code) index.
    op.create_index("links_code_key", "links", ["code"], unique=True)
    op.execute("CREATE UNIQUE INDEX links_code_lower_key ON links (lower(code))")
    op.create_index("links_workspace_idx", "links", ["workspace_id", "created_at"])
    op.create_index("links_owner_idx", "links", ["owner_id"])
    op.execute("CREATE INDEX links_tags_idx ON links USING gin (tags)")
    op.execute("CREATE INDEX links_trash_idx ON links (deleted_at) WHERE deleted_at IS NOT NULL")

    op.create_table(
        "link_events",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("company_id", sa.Integer, nullable=False, server_default=sa.text("snip_company()")),
        sa.Column("link_id", sa.Integer, nullable=False),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("detail", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["link_id", "company_id"], ["links.id", "links.company_id"],
                                ondelete="CASCADE", name="link_events_link_same_company"),
        sa.CheckConstraint("action IN ('created', 'edited', 'owner_changed', 'trashed', 'restored')", name="link_events_action_known"),
    )
    op.create_index("link_events_link_idx", "link_events", ["link_id", "at"])

    for statement in FUNCTIONS:
        op.execute(statement)

    op.execute(f"GRANT SELECT, INSERT, DELETE ON links TO {APP_ROLE}")
    op.execute(f"GRANT UPDATE ({UPDATABLE}) ON links TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON link_events TO {APP_ROLE}")  # history is never edited or removed by the app
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE links_id_seq, link_events_id_seq TO {APP_ROLE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION snip_code_taken(text) TO {APP_ROLE}")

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
    op.drop_table("link_events")
    op.drop_table("links")
    op.execute("DROP FUNCTION snip_code_taken(text)")
