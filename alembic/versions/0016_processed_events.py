"""processed_events: which messages each consumer has already handled (Phase 15; PRD FR-ID1, ID3).

    processed_events   consumer, event_id, company_id, processed_at      PRIMARY KEY (consumer, event_id)

RabbitMQ and Kafka deliver a message AT LEAST once: after a crash, a retry or a replay the same message
(same event_id) can come again. Every consumer does its work like this (services/messaging/processed_events.py):

    BEGIN
    INSERT INTO processed_events (consumer, event_id) ... ON CONFLICT DO NOTHING
    0 rows inserted?  → it's a duplicate: ROLLBACK, ack, do nothing
    1 row inserted    → do the work, COMMIT, then ack

The row and the work commit together, so "done" and "remembered as done" can't come apart. The key includes
the consumer: the email worker and the audit worker each handle the same event once.

Who may do what: only "system" (a worker), inside the event's company: see, add, and delete (the clean-up
job removes rows older than PROCESSED_EVENTS_DAYS). People never touch it.

Run:   alembic upgrade head
Undo:  alembic downgrade 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"

APP_ROLE = "snip_app"
SYSTEM_IN_COMPANY = "company_id = snip_company() AND snip_role() = 'system'"

POLICIES = [
    ("read", "SELECT", SYSTEM_IN_COMPANY, None),
    ("add", "INSERT", None, SYSTEM_IN_COMPANY),
    ("remove", "DELETE", SYSTEM_IN_COMPANY, None),
]


def upgrade():
    op.create_table(
        "processed_events",
        sa.Column("consumer", sa.String(50), nullable=False),
        sa.Column("event_id", sa.String(26), nullable=False),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
                  server_default=sa.text("snip_company()")),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("consumer", "event_id", name="processed_events_pkey"),
        # A ULID: 26 characters of Crockford base32 (no I, L, O or U).
        sa.CheckConstraint("event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'", name="processed_events_event_id_is_ulid"),
        sa.CheckConstraint("consumer ~ '^[a-z][a-z0-9_.-]*$'", name="processed_events_consumer_shape"),
    )
    op.create_index("processed_events_age_idx", "processed_events", ["company_id", "processed_at"])  # for clean-up

    op.execute(f"GRANT SELECT, INSERT, DELETE ON processed_events TO {APP_ROLE}")  # no UPDATE: a row never changes
    op.execute("ALTER TABLE processed_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE processed_events FORCE ROW LEVEL SECURITY")
    for name, command, using, check in POLICIES:
        sql = f"CREATE POLICY processed_events_{name} ON processed_events FOR {command} TO {APP_ROLE}"
        if using:
            sql += f" USING ({using})"
        if check:
            sql += f" WITH CHECK ({check})"
        op.execute(sql)


def downgrade():
    op.drop_table("processed_events")
