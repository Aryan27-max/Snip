"""Rename the roles to the ones in the product requirements (PRD v1.1, section 02).

    maintainer → coordinator     team lead: runs workspaces and every link in them
    user       → member          creates links; changes only their own
    admin, viewer                unchanged

Only the names change. The ids (1 admin, 2 coordinator, 3 member, 4 viewer) stay, so every user keeps
the same access. Nothing else stores a role name: tokens carry it, but the API always reads the role
from the database, never from the token.

Snip Cloud's project roles (admin / viewer, the "role" claim in Login with Snip ID tokens) are a
different thing and don't change.

Run:   alembic upgrade head
Undo:  alembic downgrade 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"

RENAMES = [("maintainer", "coordinator"), ("user", "member")]


def _rename(pairs):
    for old, new in pairs:
        op.execute(sa.text("UPDATE roles SET name = :new WHERE name = :old").bindparams(old=old, new=new))
    # Stop here if the table isn't what we expect (e.g. someone edited the rows by hand).
    names = {row[0] for row in op.get_bind().execute(sa.text("SELECT name FROM roles"))}
    expected = {"admin", "viewer", *(new for _, new in pairs)}
    if not expected <= names:
        raise RuntimeError(f"roles table has {sorted(names)}; expected to find {sorted(expected)}")


def upgrade():
    _rename(RENAMES)


def downgrade():
    _rename([(new, old) for old, new in RENAMES])
