"""Login with Snip: remember which scopes each one-time code was granted for.

The consent screen shows only what the app asked for (name for "profile", email for "email"),
so the ID token made from the code must carry only those claims.

    oauth_codes.scope   e.g. "openid email profile"

Run:   alembic upgrade head
Undo:  alembic downgrade 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    # Codes live 60 seconds, so old rows don't matter; the default only fills any that exist right now.
    op.add_column("oauth_codes", sa.Column("scope", sa.String(100), nullable=False, server_default="openid"))


def downgrade():
    op.drop_column("oauth_codes", "scope")
