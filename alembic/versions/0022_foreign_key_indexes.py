"""An index behind every foreign key, and one duplicate index gone (production hardening; no new tables).

Why: when a row is deleted, or its id changes, Postgres checks every table that points at it ("is anyone still
using this person?"). Without an index on the pointing column, that check reads the whole table, and so does
ON DELETE SET NULL / CASCADE. On a small table nobody notices; on audit_log or notifications in production it
turns one delete into a full scan while rows are locked.

Every foreign key now has an index that starts with its column. Two kinds:
  - nullable "who did it" columns (disabled_by, created_by, actor_id …) get a partial index
    WHERE col IS NOT NULL: most rows hold NULL, and the foreign-key check (col = id) can still use it
  - required columns (user_id, oauth_client_id, company_id …) get a plain index

Left out on purpose: users.role_id. It points at `roles`, 4 rows that are never deleted, and an index on a
column with 4 values would only slow down writes.

Dropped: links_code_key, unique (code). links_code_lower_key, unique (lower(code)), already makes every code
unique, and every lookup (the redirect, "is this alias free?") goes through lower(code).

The indexes are built CONCURRENTLY: Postgres builds them without blocking writes to the table, so this
can run on a live database. That can't happen inside a transaction, so this migration runs outside one
(autocommit). If a build is interrupted it can leave an INVALID index behind: `alembic downgrade 0021`, then
upgrade again.

Run:   alembic upgrade head
Undo:  alembic downgrade 0021
"""

from alembic import op

revision = "0022"
down_revision = "0021"

# (table, column, nullable): the foreign-key columns no index started with at 0021
COLUMNS = [
    ("audit_log", "actor_id", True),
    ("link_events", "user_id", True),
    ("link_shares", "shared_by", True),
    ("links", "deleted_by", True),
    ("links", "updated_by", True),
    ("magic_links", "sent_by", True),
    ("notification_prefs", "company_id", False),
    ("notifications", "company_id", False),
    ("oauth_clients", "company_id", False),
    ("oauth_clients", "created_by", True),
    ("oauth_codes", "oauth_client_id", False),
    ("oauth_codes", "user_id", False),
    ("oauth_consents", "user_id", False),
    ("project_members", "user_id", False),
    ("report_schedules", "company_id", False),
    ("report_schedules", "workspace_id", True),
    ("reports", "company_id", False),
    ("reports", "schedule_id", True),
    ("reports", "workspace_id", True),
    ("users", "disabled_by", True),
    ("users", "invited_by", True),
    ("workspace_members", "added_by", True),
    ("workspaces", "archived_by", True),
    ("workspaces", "created_by", True),
]


def name(table: str, column: str) -> str:
    return f"{table}_{column}_fk_idx"


def upgrade():
    with op.get_context().autocommit_block():
        for table, column, nullable in COLUMNS:
            where = f" WHERE {column} IS NOT NULL" if nullable else ""
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name(table, column)} ON {table} ({column}){where}")
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS links_code_key")


def downgrade():
    with op.get_context().autocommit_block():
        op.execute("CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS links_code_key ON links (code)")
        for table, column, _ in reversed(COLUMNS):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name(table, column)}")
