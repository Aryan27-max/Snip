"""email_log: every email the worker tried to send, and how it went (Phase 17; PRD FR-EM1, EM2, EM4).

    email_log   event_id (the email.send message's ULID), company_id, user_id, template, recipient, priority,
                status, attempts, last_response, next_try_at, created_at, updated_at, sent_at

One row per email (per message), written by the email worker: created on the first attempt, updated on every
attempt after that. The admin's "Email log" page reads it (template, recipient, attempt n/4, the SMTP server's
last answer, next try, status).

    status    sent      the SMTP server accepted it
              retrying  a temporary failure (4xx, timeout, refused); it waits in a retry queue until next_try_at
              failed    gave up: 4 attempts failed, or a permanent failure (5xx, the code expired). It sits in
                        email.send.dlq until an admin presses Retry
              queued    an admin pressed Retry: it's back in email.send

What is NOT stored: the subject and the body. A sign-in code's subject is "123456 is your Snip sign-in code",
and invites and resets carry one-time links. Those travel only inside the message, encrypted.

Who may do what (row-level security):
  see      the company's admins and the worker ("system"); a person also sees their own rows (so a sign-in can
           say "we couldn't email your code, ask for a new one": FR-EM6)
  add      the worker only
  change   the worker; an admin only the columns a Retry resets (status, attempts, next_try_at, updated_at)
  delete   nobody (rows go with their company or person: ON DELETE CASCADE)

Run:   alembic upgrade head
Undo:  alembic downgrade 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"

APP_ROLE = "snip_app"
COMPANY = "company_id = snip_company()"
SYSTEM_IN_COMPANY = f"{COMPANY} AND snip_role() = 'system'"
MANAGERS = f"{COMPANY} AND snip_role() IN ('admin', 'system')"

POLICIES = [
    ("read", "SELECT", f"{COMPANY} AND (snip_role() IN ('admin', 'system') OR user_id = snip_user())", None),
    ("add", "INSERT", None, SYSTEM_IN_COMPANY),
    ("change", "UPDATE", MANAGERS, MANAGERS),
]


def upgrade():
    op.create_table(
        "email_log",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("event_id", sa.String(26), nullable=False),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
                  server_default=sa.text("snip_company()")),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("template", sa.String(40), nullable=False),
        sa.Column("recipient", sa.String(320), nullable=False),
        sa.Column("priority", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("last_response", sa.String(500)),
        sa.Column("next_try_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("event_id", name="email_log_event_key"),
        sa.CheckConstraint("event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'", name="email_log_event_id_is_ulid"),
        sa.CheckConstraint("status IN ('queued', 'sent', 'retrying', 'failed')", name="email_log_status_known"),
        sa.CheckConstraint("attempts >= 0 AND priority BETWEEN 0 AND 10", name="email_log_numbers_sane"),
    )
    op.create_index("email_log_company_idx", "email_log", ["company_id", sa.text("id DESC")])  # the admin's list
    op.create_index("email_log_failed_idx", "email_log", ["company_id"], postgresql_where=sa.text("status = 'failed'"))
    op.create_index("email_log_user_idx", "email_log", ["user_id", "template", sa.text("id DESC")])  # FR-EM6 check

    op.execute(f"GRANT SELECT, INSERT ON email_log TO {APP_ROLE}")
    op.execute(f"GRANT UPDATE (status, attempts, last_response, next_try_at, updated_at, sent_at) ON email_log TO {APP_ROLE}")
    op.execute("ALTER TABLE email_log ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE email_log FORCE ROW LEVEL SECURITY")
    for name, command, using, check in POLICIES:
        sql = f"CREATE POLICY email_log_{name} ON email_log FOR {command} TO {APP_ROLE}"
        if using:
            sql += f" USING ({using})"
        if check:
            sql += f" WITH CHECK ({check})"
        op.execute(sql)


def downgrade():
    op.drop_table("email_log")
