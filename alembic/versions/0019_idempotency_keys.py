"""idempotency_keys: "I already did this request" for POST /links (and POST /reports later) (Phase 18; PRD FR-ID2).

    idempotency_keys   user_id, endpoint, key, company_id, request_hash, status_code, response, created_at,
                       expires_at                                         PRIMARY KEY (user_id, endpoint, key)

A client that isn't sure its request arrived (a timeout, a double click, a retry) sends the same
Idempotency-Key header again. The first request's row is inserted in the SAME transaction that creates the
link, with the response it gave; a repeat within 24 hours gets that response back and creates nothing.
The same key with a different body is refused (422). Keys are per person and per endpoint, so one person's
key can never return another person's response.

    request_hash   sha256 of the request body (as parsed, keys sorted): tells "the same request again" from
                   "a different request with a reused key"
    response       the first response's JSON; status_code its status (201)
    expires_at     created_at + IDEMPOTENCY_HOURS (24); after that the key may be used again, and the clean-up
                   job deletes the row

Who may do what (row-level security): a person sees, adds, changes and deletes only their own keys; the
worker ("system") may see and delete them (clean-up). Admins get no special view: these are private.

Run:   alembic upgrade head
Undo:  alembic downgrade 0018
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019"
down_revision = "0018"

APP_ROLE = "snip_app"
COMPANY = "company_id = snip_company()"
OWN = f"{COMPANY} AND user_id = snip_user()"
OWN_OR_SYSTEM = f"{COMPANY} AND (user_id = snip_user() OR snip_role() = 'system')"

POLICIES = [
    ("read", "SELECT", OWN_OR_SYSTEM, None),
    ("add", "INSERT", None, OWN),
    ("change", "UPDATE", OWN, OWN),
    ("remove", "DELETE", OWN_OR_SYSTEM, None),
]


def upgrade():
    op.create_table(
        "idempotency_keys",
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("endpoint", sa.String(60), nullable=False),  # e.g. "POST /links"
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
                  server_default=sa.text("snip_company()")),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.SmallInteger),
        sa.Column("response", JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "endpoint", "key", name="idempotency_keys_pkey"),
        sa.CheckConstraint("key ~ '^[!-~]{1,255}$'", name="idempotency_keys_key_printable"),  # visible ASCII, no spaces
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="idempotency_keys_hash_is_sha256"),
        sa.CheckConstraint("expires_at > created_at", name="idempotency_keys_expire_later"),
    )
    op.create_index("idempotency_keys_expiry_idx", "idempotency_keys", ["company_id", "expires_at"])  # for clean-up

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys TO {APP_ROLE}")
    op.execute("ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE idempotency_keys FORCE ROW LEVEL SECURITY")
    for name, command, using, check in POLICIES:
        sql = f"CREATE POLICY idempotency_keys_{name} ON idempotency_keys FOR {command} TO {APP_ROLE}"
        if using:
            sql += f" USING ({using})"
        if check:
            sql += f" WITH CHECK ({check})"
        op.execute(sql)


def downgrade():
    op.drop_table("idempotency_keys")
