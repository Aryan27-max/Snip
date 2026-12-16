"""Admin console: Users (PRD v1.1 section 05, FR-I1 to FR-I8, and FR-A5).

1. users: disabling someone, and when they last signed in
       disabled_at, disabled_by, disabled_reason   set by "Disable", cleared by "Enable"
       last_sign_in_at                             set every time a session starts
   A disabled person can't sign in: the database refuses disabled_at with is_active = true.
   Disabling keeps the person (and later their links) for audit; nothing is deleted.

2. magic_links: links are kept after they stop working, so the page can say WHY a link doesn't work
       used_at        the link was used (it used to be deleted)
       revoked_at     the admin pressed Revoke
       sent_by        which admin sent it
       note           the admin's optional personal note in the invite email (300 characters)
       resends, resends_since   "Resend" at most 5 times in 24 hours per person

3. sessions.signed_in_with may also be "invite": opening an invite link and setting a password
   signs you in at once (FR-I5).

Run:   alembic upgrade head
Undo:  alembic downgrade 0008    (disabled people stay unable to sign in: is_active stays false)
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"

OLD_METHODS = ("password", "code", "password+code", "google", "google+code", "signup")
NEW_METHODS = (*OLD_METHODS, "invite")


def quoted(values) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade():
    # ---------- 1. users ----------
    op.add_column("users", sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("disabled_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.add_column("users", sa.Column("disabled_reason", sa.String(200), nullable=True))
    op.add_column("users", sa.Column("last_sign_in_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("users_disabled_cant_sign_in", "users", "disabled_at IS NULL OR NOT is_active")
    # Best guess for people who already signed in: their newest session.
    op.execute("UPDATE users u SET last_sign_in_at = (SELECT max(created_at) FROM sessions s WHERE s.user_id = u.id)")

    # ---------- 2. magic_links ----------
    op.add_column("magic_links", sa.Column("used_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("magic_links", sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("magic_links", sa.Column("sent_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.add_column("magic_links", sa.Column("note", sa.String(300), nullable=True))
    op.add_column("magic_links", sa.Column("resends", sa.Integer, nullable=False, server_default="0"))
    op.add_column("magic_links", sa.Column("resends_since", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("magic_links_resends_in_range", "magic_links", "resends BETWEEN 0 AND 5")
    op.execute("UPDATE magic_links m SET sent_by = u.invited_by FROM users u WHERE u.id = m.user_id AND m.purpose = 'invite'")

    # ---------- 3. sessions ----------
    op.drop_constraint("sessions_signed_in_with_known", "sessions", type_="check")
    op.create_check_constraint("sessions_signed_in_with_known", "sessions", f"signed_in_with IN ({quoted(NEW_METHODS)})")


def downgrade():
    op.execute("DELETE FROM sessions WHERE signed_in_with = 'invite'")
    op.drop_constraint("sessions_signed_in_with_known", "sessions", type_="check")
    op.create_check_constraint("sessions_signed_in_with_known", "sessions", f"signed_in_with IN ({quoted(OLD_METHODS)})")

    op.execute("DELETE FROM magic_links WHERE used_at IS NOT NULL OR revoked_at IS NOT NULL")  # 0008 deleted used links
    op.drop_constraint("magic_links_resends_in_range", "magic_links", type_="check")
    for column in ("resends_since", "resends", "note", "sent_by", "revoked_at", "used_at"):
        op.drop_column("magic_links", column)

    op.drop_constraint("users_disabled_cant_sign_in", "users", type_="check")
    for column in ("last_sign_in_at", "disabled_reason", "disabled_by", "disabled_at"):
        op.drop_column("users", column)
