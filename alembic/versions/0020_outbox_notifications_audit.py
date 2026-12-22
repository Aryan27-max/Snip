"""The outbox, in-app notifications, notification choices and the audit log (Phase 20; PRD FR-MQ6, FR-N1, N2, AC19).

    outbox               events waiting to be sent to RabbitMQ: written in the SAME transaction as the change they
                         describe (a link shared, a user invited ...), then published by the relay in the worker
                         (services/messaging/outbox.py). A crash between the commit and the publish loses nothing (FR-MQ6)
    notifications        one in-app notice for one person (the Notifications page, FR-N1)
    notification_prefs   a person's choice for one kind of notice: in-app and/or email (FR-N2). No row = the
                         default for that kind. Sign-in codes and password resets are always on: no row may exist
    audit_log            one row per event: who did what to what, when. Append-only: the app can add and read
                         rows, never change or delete them

    outbox          id, company_id, event_id, type, payload, exchange, routing_key, delay_ms, created_at, published_at
    notifications   id, company_id, user_id, event_id, type, title, body, link, read_at, created_at
                    UNIQUE (user_id, event_id): one notice per person per event, however often it's delivered
    notification_prefs   user_id, event_type (PK), company_id, in_app, email, updated_at
    audit_log       id, company_id, event_id (UNIQUE), event, actor_id, target, at, details

Who may do what (row-level security, as everywhere: inside one company only):
  outbox               anyone may add (the request that makes the change); only the relay ("system") reads,
                       marks as sent and deletes. snip_outbox_companies() tells the relay which companies have
                       events waiting (it can't return any rows)
  notifications        a person reads their own and marks them read; only the worker ("system") adds them
  notification_prefs   a person reads and changes their own; the worker reads them
  audit_log            the company's admins (and the worker) read; only the worker adds; nobody changes or deletes

Run:   alembic upgrade head
Undo:  alembic downgrade 0019
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0020"
down_revision = "0019"

APP_ROLE = "snip_app"
COMPANY = "company_id = snip_company()"
SYSTEM_IN_COMPANY = f"{COMPANY} AND snip_role() = 'system'"
MINE = f"{COMPANY} AND user_id = snip_user()"
MINE_OR_SYSTEM = f"{COMPANY} AND (user_id = snip_user() OR snip_role() = 'system')"
ULID = "'^[0-9A-HJKMNP-TV-Z]{26}$'"
SECURITY_EVENTS = "('sign_in_code', 'password_reset')"  # always on: services/notify/notifications.py, SECURITY

POLICIES = {
    "outbox": [
        ("add", "INSERT", None, COMPANY),
        ("read", "SELECT", SYSTEM_IN_COMPANY, None),
        ("change", "UPDATE", SYSTEM_IN_COMPANY, SYSTEM_IN_COMPANY),
        ("remove", "DELETE", SYSTEM_IN_COMPANY, None),
    ],
    "notifications": [
        ("read", "SELECT", MINE_OR_SYSTEM, None),
        ("add", "INSERT", None, SYSTEM_IN_COMPANY),
        ("change", "UPDATE", MINE, MINE),
    ],
    "notification_prefs": [
        ("read", "SELECT", MINE_OR_SYSTEM, None),
        ("add", "INSERT", None, MINE),
        ("change", "UPDATE", MINE, MINE),
        ("remove", "DELETE", MINE, None),
    ],
    "audit_log": [
        ("read", "SELECT", f"{COMPANY} AND snip_role() IN ('admin', 'system')", None),
        ("add", "INSERT", None, SYSTEM_IN_COMPANY),
    ],
}
GRANTS = {
    "outbox": ["SELECT, INSERT, DELETE", "UPDATE (published_at)"],
    "notifications": ["SELECT, INSERT", "UPDATE (read_at)"],
    "notification_prefs": ["SELECT, INSERT, DELETE", "UPDATE (in_app, email, updated_at)"],
    "audit_log": ["SELECT, INSERT"],  # append-only: no UPDATE, no DELETE
}


def company_column() -> sa.Column:
    return sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
                     server_default=sa.text("snip_company()"))


def upgrade():
    op.create_table(
        "outbox",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        company_column(),
        sa.Column("event_id", sa.String(26), nullable=False),
        sa.Column("type", sa.String(100), nullable=False),
        sa.Column("payload", JSONB, nullable=False, server_default="{}"),
        sa.Column("exchange", sa.String(20), nullable=False),  # snip.events or snip.delay
        sa.Column("routing_key", sa.String(100), nullable=False),
        sa.Column("delay_ms", sa.BigInteger),  # a message that waits (trash.erase): its wait
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),  # = the event's occurred_at
        sa.Column("published_at", sa.DateTime(timezone=True)),  # NULL until the relay has sent it
        sa.UniqueConstraint("event_id", name="outbox_event_key"),
        sa.CheckConstraint(f"event_id ~ {ULID}", name="outbox_event_id_is_ulid"),
        sa.CheckConstraint("exchange IN ('snip.events', 'snip.delay')", name="outbox_exchange_known"),
        # RabbitMQ 4.4 refuses a wait over 10 years (315,360,000,000 ms)
        sa.CheckConstraint("delay_ms IS NULL OR delay_ms BETWEEN 0 AND 315360000000", name="outbox_delay_fits"),
    )
    # The relay's question, "what's waiting in this company?", reads only this small index.
    op.create_index("outbox_waiting_idx", "outbox", ["company_id", "id"], postgresql_where=sa.text("published_at IS NULL"))

    op.create_table(
        "notifications",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        company_column(),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", sa.String(26), nullable=False),  # the event it tells about
        sa.Column("type", sa.String(40), nullable=False),  # link.shared, share.expiring ...
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.String(500), nullable=False, server_default=""),
        sa.Column("link", sa.String(300)),  # where clicking it goes, a page of the app such as /shared
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "event_id", name="notifications_once_per_event"),  # AC19
    )
    op.create_index("notifications_feed_idx", "notifications", ["user_id", sa.text("id DESC")])
    op.create_index("notifications_unread_idx", "notifications", ["user_id"], postgresql_where=sa.text("read_at IS NULL"))

    op.create_table(
        "notification_prefs",
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("event_type", sa.String(40), primary_key=True),
        company_column(),
        sa.Column("in_app", sa.Boolean, nullable=False),
        sa.Column("email", sa.Boolean, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(f"event_type NOT IN {SECURITY_EVENTS}", name="notification_prefs_security_always_on"),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        company_column(),
        sa.Column("event_id", sa.String(26), nullable=False),
        sa.Column("event", sa.String(100), nullable=False),  # the event type, e.g. link.shared
        sa.Column("actor_id", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),  # NULL: Snip itself
        sa.Column("target", sa.String(100)),  # what it was done to, e.g. "link:12", "user:7"
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),  # when it happened (the event's time)
        sa.Column("details", JSONB, nullable=False, server_default="{}"),
        sa.UniqueConstraint("event_id", name="audit_log_once_per_event"),  # AC19
        sa.CheckConstraint(f"event_id ~ {ULID}", name="audit_log_event_id_is_ulid"),
    )
    op.create_index("audit_log_company_idx", "audit_log", ["company_id", sa.text("id DESC")])

    op.execute("""CREATE FUNCTION snip_outbox_companies() RETURNS SETOF integer
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT DISTINCT company_id FROM outbox WHERE published_at IS NULL ORDER BY 1 $$""")
    op.execute("REVOKE ALL ON FUNCTION snip_outbox_companies() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION snip_outbox_companies() TO {APP_ROLE}")

    for table, policies in POLICIES.items():
        for grant in GRANTS[table]:
            op.execute(f"GRANT {grant} ON {table} TO {APP_ROLE}")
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
    op.execute("DROP FUNCTION snip_outbox_companies()")
    for table in reversed(list(POLICIES)):
        op.drop_table(table)
