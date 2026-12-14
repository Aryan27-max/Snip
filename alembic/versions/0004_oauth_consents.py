"""Login with Snip: remember who already clicked "Allow" for an app, so the consent screen shows once.

    oauth_consents   one row per (project, person). Deleted with either.

Run:   alembic upgrade head
Undo:  alembic downgrade 0003   (everyone sees the consent screen again next time)
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.create_table(
        "oauth_consents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("oauth_client_id", sa.Integer, sa.ForeignKey("oauth_clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("oauth_client_id", "user_id"),
    )


def downgrade():
    op.drop_table("oauth_consents")
