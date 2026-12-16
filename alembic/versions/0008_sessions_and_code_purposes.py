"""Sessions and codes with a purpose (PRD v1.1, section 03: sign-in hardening).

1. sessions: one row per signed-in browser
       token_hash      SHA-256 of the secret in the httpOnly snip_session cookie (never the secret itself)
       signed_in_with  how they proved who they are: password, code, password+code, google, google+code, signup
       user_agent      the browser, shown on the account page ("Chrome on macOS")
       created_at, last_seen_at, expires_at
   A session ends when it's past expires_at (SESSION_HOURS after sign-in), when it's been idle for
   SESSION_IDLE_MINUTES, when the person signs out, or when their password changes.

2. login_otps gets a purpose, so a code made for one thing can't be used for another:
       signup       confirm a new company's first admin
       signin       sign in with just a code (not admins)
       second_step  an admin's code after a correct password
       google_step  an admin's code after signing in with Google
       reset        forgot password
   One live code per person per purpose (it used to be one per person).
   Codes waiting when this runs are deleted: ask for a new one (they last minutes anyway).

Run:   alembic upgrade head
Undo:  alembic downgrade 0007    (drops sessions: everyone signs in again; codes lose their purpose)
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"

PURPOSES = ("signup", "signin", "second_step", "google_step", "reset")
METHODS = ("password", "code", "password+code", "google", "google+code", "signup")


def quoted(values) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade():
    # ---------- 1. sessions ----------
    op.create_table(
        "sessions",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("signed_in_with", sa.String(20), nullable=False),
        sa.Column("user_agent", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"signed_in_with IN ({quoted(METHODS)})", name="sessions_signed_in_with_known"),
        sa.CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="sessions_token_hash_is_sha256"),
    )

    # ---------- 2. codes with a purpose ----------
    op.execute("DELETE FROM login_otps")
    op.add_column("login_otps", sa.Column("purpose", sa.String(20), nullable=False))
    op.drop_constraint("login_otps_user_id_key", "login_otps", type_="unique")
    op.create_unique_constraint("login_otps_user_id_purpose_key", "login_otps", ["user_id", "purpose"])
    op.create_check_constraint("login_otps_purpose_known", "login_otps", f"purpose IN ({quoted(PURPOSES)})")


def downgrade():
    op.execute("DELETE FROM login_otps")
    op.drop_constraint("login_otps_purpose_known", "login_otps", type_="check")
    op.drop_constraint("login_otps_user_id_purpose_key", "login_otps", type_="unique")
    op.create_unique_constraint("login_otps_user_id_key", "login_otps", ["user_id"])
    op.drop_column("login_otps", "purpose")
    op.drop_table("sessions")
