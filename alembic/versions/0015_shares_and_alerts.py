"""Single-link shares with Viewers (PRD v1.1 section 8, Option B: FR-S1–S5) and the per-link limit alert.

    link_shares   id, company_id, link_id, user_id, shared_by, created_at, expires_at
    link_alerts   id, company_id, link_id, kind, window_start, created_at

Sharing (Option B). Option A, adding a Viewer to a workspace, already exists (workspace_members). Option B
gives one active Viewer one link and its stats, nothing else in that workspace, until an end date:
    FR-S1  only an ACTIVE Viewer (invited by an admin, signed up, not disabled) can be given a link
    FR-S3  every share has an end date; an expired share stops working by itself: the read rule compares
           expires_at with now(), so no job has to run
    FR-S4  a link is readable by its workspace's people OR by someone with an unexpired share, who is active
Sharing one link again updates its end date (one row per link and person).

Who may do what (the API checks, and these policies check again):
    share, change the end date   the workspace's coordinators: any link; its members: only their own;
                                 live links in live workspaces only; the person must be an active Viewer
    remove a share               the workspace's coordinators, the link's owner
    see a link's shares          those two, and the person it's shared with (their own row)

The alert (PRD section 9: "same short code, all IPs, 5,000 / min → 429; Coordinator sees an alert"). The
redirect writes one row the first time a link goes over its limit in a minute. Only the coordinators of the
link's workspace can read them; only the system writes them; nobody changes them.

Two helper functions run with the owner's rights, because a rule on links can't read link_shares through
link_shares' own rules (which read links: Postgres would go round in circles):
    snip_shared_with_me(link)   true if the current person holds an unexpired share of that link
    snip_shared_workspace(ws)   that workspace's NAME, only if the current person holds an unexpired share of
                                a live link in it ("Shared with me" shows it). Nothing else about the workspace.

Sharing and unsharing are written to link_events like other changes ("every change is logged").

Run:   alembic upgrade head
Undo:  alembic downgrade 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"

APP_ROLE = "snip_app"
COMPANY = "company_id = snip_company()"

# links: the rules from 0013, with one more way to see a live link: an unexpired share.
IN_IT = "snip_workspace_role(workspace_id) IS NOT NULL"
RUNS_IT = "snip_workspace_role(workspace_id) = 'coordinator'"
CAN_SEE_BEFORE = f"(snip_role() IN ('coordinator', 'system') OR {IN_IT})"
CAN_SEE_NOW = f"(snip_role() IN ('coordinator', 'system') OR {IN_IT} OR snip_shared_with_me(id))"
TRASH_OK = f"(deleted_at IS NULL OR snip_role() = 'system' OR owner_id = snip_user() OR {RUNS_IT})"


def links_read(can_see: str) -> str:
    return f"CREATE POLICY links_read ON links FOR SELECT TO {APP_ROLE} USING ({COMPANY} AND {can_see} AND {TRASH_OK})"


# The link (of this row) may be shared by the current person: its coordinators, or its owner as a member.
MANAGES = ("(snip_workspace_role(l.workspace_id) = 'coordinator' "
           "OR (l.owner_id = snip_user() AND snip_workspace_role(l.workspace_id) = 'member'))")
SHARER = (f"EXISTS (SELECT 1 FROM links l JOIN workspaces w ON w.id = l.workspace_id WHERE l.id = link_id "
          f"AND l.deleted_at IS NULL AND w.archived_at IS NULL AND {MANAGES})")
MANAGER = f"EXISTS (SELECT 1 FROM links l WHERE l.id = link_id AND {MANAGES})"
ACTIVE_VIEWER = ("EXISTS (SELECT 1 FROM users u JOIN roles r ON r.id = u.role_id WHERE u.id = user_id "
                 "AND u.is_active AND u.disabled_at IS NULL AND r.name = 'viewer')")

POLICIES = {
    "link_shares": [
        ("read", "SELECT", f"{COMPANY} AND (snip_role() = 'system' OR user_id = snip_user() OR {MANAGER})", None),
        ("add", "INSERT", None, f"{COMPANY} AND shared_by = snip_user() AND {SHARER} AND {ACTIVE_VIEWER}"),
        ("change", "UPDATE", f"{COMPANY} AND {SHARER}", f"{COMPANY} AND shared_by = snip_user() AND {SHARER} AND {ACTIVE_VIEWER}"),
        ("remove", "DELETE", f"{COMPANY} AND (snip_role() = 'system' OR {MANAGER})", None),
    ],
    "link_alerts": [
        ("read", "SELECT", f"{COMPANY} AND (snip_role() = 'system' OR EXISTS (SELECT 1 FROM links l WHERE l.id = link_id "
                           "AND snip_workspace_role(l.workspace_id) = 'coordinator'))", None),
        ("add", "INSERT", None, f"{COMPANY} AND snip_role() = 'system'"),
    ],
}

FUNCTIONS = [
    """CREATE FUNCTION snip_shared_with_me(link integer) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT EXISTS (SELECT 1 FROM link_shares s JOIN users u ON u.id = s.user_id
              WHERE s.link_id = link AND s.user_id = snip_user() AND s.company_id = snip_company()
              AND s.expires_at > now() AND u.is_active AND u.disabled_at IS NULL) $$""",
    """CREATE FUNCTION snip_shared_workspace(ws integer) RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT w.name FROM workspaces w WHERE w.id = ws AND w.company_id = snip_company()
              AND EXISTS (SELECT 1 FROM link_shares s JOIN links l ON l.id = s.link_id
                          WHERE l.workspace_id = ws AND l.deleted_at IS NULL AND s.user_id = snip_user()
                          AND s.company_id = snip_company() AND s.expires_at > now()) $$""",
    "REVOKE ALL ON FUNCTION snip_shared_with_me(integer), snip_shared_workspace(integer) FROM PUBLIC",
]

ACTIONS_BEFORE = "('created', 'edited', 'owner_changed', 'trashed', 'restored')"
ACTIONS_NOW = "('created', 'edited', 'owner_changed', 'trashed', 'restored', 'shared', 'unshared')"


def upgrade():
    op.create_table(
        "link_shares",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("company_id", sa.Integer, nullable=False, server_default=sa.text("snip_company()")),
        sa.Column("link_id", sa.Integer, nullable=False),
        sa.Column("user_id", sa.Integer, nullable=False),
        sa.Column("shared_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),  # FR-S3: always an end date
        sa.ForeignKeyConstraint(["link_id", "company_id"], ["links.id", "links.company_id"],
                                ondelete="CASCADE", name="link_shares_link_same_company"),
        sa.ForeignKeyConstraint(["user_id", "company_id"], ["users.id", "users.company_id"],
                                ondelete="CASCADE", name="link_shares_user_same_company"),
        sa.UniqueConstraint("link_id", "user_id", name="link_shares_once"),
        sa.CheckConstraint("expires_at > created_at", name="link_shares_ends_later"),
    )
    op.create_index("link_shares_user_idx", "link_shares", ["user_id", "expires_at"])

    op.create_table(
        "link_alerts",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("company_id", sa.Integer, nullable=False, server_default=sa.text("snip_company()")),
        sa.Column("link_id", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False, server_default="code_limit"),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),  # the minute it went over
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["link_id", "company_id"], ["links.id", "links.company_id"],
                                ondelete="CASCADE", name="link_alerts_link_same_company"),
        sa.UniqueConstraint("link_id", "kind", "window_start", name="link_alerts_once_a_minute"),
        sa.CheckConstraint("kind IN ('code_limit')", name="link_alerts_kind_known"),
    )
    op.create_index("link_alerts_recent_idx", "link_alerts", ["company_id", "created_at"])

    for statement in FUNCTIONS:
        op.execute(statement)
    op.execute(f"GRANT SELECT, INSERT, DELETE ON link_shares TO {APP_ROLE}")
    op.execute(f"GRANT UPDATE (expires_at, shared_by, created_at) ON link_shares TO {APP_ROLE}")  # never who or which link
    op.execute(f"GRANT SELECT, INSERT ON link_alerts TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE link_shares_id_seq, link_alerts_id_seq TO {APP_ROLE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION snip_shared_with_me(integer), snip_shared_workspace(integer) TO {APP_ROLE}")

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

    op.execute("DROP POLICY links_read ON links")
    op.execute(links_read(CAN_SEE_NOW))
    op.execute("ALTER TABLE link_events DROP CONSTRAINT link_events_action_known")
    op.execute(f"ALTER TABLE link_events ADD CONSTRAINT link_events_action_known CHECK (action IN {ACTIONS_NOW})")


def downgrade():
    op.execute("DELETE FROM link_events WHERE action IN ('shared', 'unshared')")
    op.execute("ALTER TABLE link_events DROP CONSTRAINT link_events_action_known")
    op.execute(f"ALTER TABLE link_events ADD CONSTRAINT link_events_action_known CHECK (action IN {ACTIONS_BEFORE})")
    op.execute("DROP POLICY links_read ON links")
    op.execute(links_read(CAN_SEE_BEFORE))
    op.drop_table("link_alerts")
    op.drop_table("link_shares")
    op.execute("DROP FUNCTION snip_shared_with_me(integer)")
    op.execute("DROP FUNCTION snip_shared_workspace(integer)")
