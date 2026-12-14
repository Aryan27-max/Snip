"""The whole database in one migration (version 3).

    companies ─┐
               ├─< users >── roles
               │     │
               │     ├──< login_otps    one pending 6-digit login code per user
               │     └──< magic_links   one open invite link + one open reset link per user

Run:   alembic upgrade head     (creates everything)
Undo:  alembic downgrade base   (drops everything, all data is lost)
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    # ---------- companies: one row per tenant ----------
    op.create_table(
        "companies",
        sa.Column("id", sa.Integer, primary_key=True),  # internal id, used by foreign keys
        sa.Column("tenant_id", sa.Uuid, nullable=False, unique=True),  # public id, goes in the JWT
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("domain", sa.String(120), nullable=False, unique=True),  # oracle.com → ag2045@oracle.com
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    # ---------- roles: four fixed rows ----------
    roles = op.create_table(
        "roles",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(20), nullable=False, unique=True),
    )
    op.bulk_insert(
        roles,
        [
            {"id": 1, "name": "admin"},
            {"id": 2, "name": "maintainer"},
            {"id": 3, "name": "user"},
            {"id": 4, "name": "viewer"},
        ],
    )

    # ---------- users: invited (inactive) until they use their activation link ----------
    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("role_id", sa.Integer, sa.ForeignKey("roles.id"), nullable=False),
        sa.Column("full_name", sa.String(100), nullable=False),
        sa.Column("username", sa.String(50), nullable=False, unique=True),  # unique across ALL companies
        sa.Column("personal_email", sa.String(254), nullable=False, unique=True),  # real inbox: every email goes here
        sa.Column("company_email", sa.String(254), unique=True),  # login email; NULL until activated
        sa.Column("password_hash", sa.String(255)),  # bcrypt(sha256(password)); NULL until activated
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("invited_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),  # NULL for the first admin
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
    )

    # ---------- login_otps: the 6-digit code emailed at login ----------
    op.create_table(
        "login_otps",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("code_hash", sa.String(64), nullable=False),  # HMAC-SHA256, never the code itself
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),  # for the 60-second resend cooldown
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),  # created_at + 5 minutes
    )

    # ---------- magic_links: invite links and reset links ----------
    op.create_table(
        "magic_links",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.String(10), nullable=False),  # 'invite' (48 hours) or 'reset' (15 minutes)
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),  # SHA-256 of the token in the link
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "purpose"),  # one open link of each kind per user
        sa.CheckConstraint("purpose IN ('invite', 'reset')", name="magic_links_purpose_check"),
    )


def downgrade():
    # Reverse order: tables that point at others go first.
    op.drop_table("magic_links")
    op.drop_table("login_otps")
    op.drop_table("users")
    op.drop_table("roles")
    op.drop_table("companies")
