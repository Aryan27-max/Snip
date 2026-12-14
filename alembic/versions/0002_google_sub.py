"""Sign in with Google: remember which Google account belongs to which user.

Adds users.google_sub: Google's permanent id for a person (the "sub" claim in Google's ID token).
It's NULL until that user first signs in with Google. Unique: one Google account → one Snip user.

Run:   alembic upgrade head
Undo:  alembic downgrade 0001   (drops the column; people are simply linked again on their next Google sign-in)
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.add_column("users", sa.Column("google_sub", sa.String(255), nullable=True))
    op.create_unique_constraint("users_google_sub_key", "users", ["google_sub"])


def downgrade():
    op.drop_constraint("users_google_sub_key", "users", type_="unique")
    op.drop_column("users", "google_sub")
