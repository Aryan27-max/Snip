"""Login with Snip: the tables Snip needs to be a sign-in provider for outside apps (Snip Cloud).

    companies ─< oauth_clients            one row per Snip Cloud project (client_id + hashed secret)
                    ├──< oauth_redirect_uris   exact addresses Snip may send the browser back to
                    ├──< project_members       the allowlist: who may sign in, tagged admin or viewer
                    └──< oauth_codes           one-time codes (60 seconds, used once, hashed)

Snip's signing key is NOT in the database: it's a PEM file (see services/auth/signing_keys.py).

Run:   alembic upgrade head
Undo:  alembic downgrade 0002   (drops these four tables and every project in them)
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    # ---------- oauth_clients: one row per Snip Cloud project ----------
    op.create_table(
        "oauth_clients",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id"), nullable=False),  # owner company
        sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("name", sa.String(100), nullable=False),  # shown on the consent screen
        sa.Column("client_id", sa.String(64), nullable=False, unique=True),  # public
        sa.Column("client_secret_hash", sa.String(64), nullable=False),  # SHA-256, never the secret
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    # ---------- oauth_redirect_uris: where Snip may send the browser back (exact match) ----------
    op.create_table(
        "oauth_redirect_uris",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("oauth_client_id", sa.Integer, sa.ForeignKey("oauth_clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("uri", sa.String(500), nullable=False),
        sa.UniqueConstraint("oauth_client_id", "uri"),
    )

    # ---------- project_members: the allowlist ----------
    op.create_table(
        "project_members",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("oauth_client_id", sa.Integer, sa.ForeignKey("oauth_clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),  # 'admin' or 'viewer' → the ID token's "role" claim
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("oauth_client_id", "user_id"),  # one tag per person per project
        sa.CheckConstraint("role IN ('admin', 'viewer')", name="project_members_role_check"),
    )

    # ---------- oauth_codes: one-time codes from handshake 1 ----------
    op.create_table(
        "oauth_codes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("oauth_client_id", sa.Integer, sa.ForeignKey("oauth_clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),  # SHA-256 of the code
        sa.Column("redirect_uri", sa.String(500), nullable=False),
        sa.Column("code_challenge", sa.String(128), nullable=False),  # PKCE, S256 only
        sa.Column("nonce", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),  # created_at + 60 seconds
    )


def downgrade():
    # Tables that point at oauth_clients go first.
    op.drop_table("oauth_codes")
    op.drop_table("project_members")
    op.drop_table("oauth_redirect_uris")
    op.drop_table("oauth_clients")
