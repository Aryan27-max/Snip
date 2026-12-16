"""One work email per account (PRD v1.1, sections 03 and 14).

Before: three ways to name a person
    username         riya_k               (unique, made up at invite time)
    personal_email   riya@gmail.com       (where invites and codes went)
    company_email    rk4821@acme.in       (generated at activation; what you signed in with)

After: one
    email            riya@acme.in         (the work email on the company's domain: sign-in, codes, invites)

How existing rows move:
    active people         email = their company email (what they already sign in with)
    not yet activated     email = their invite address, if it's on the company's domain;
                          otherwise they're removed (they never had an account: invite them again)

Rules the database now keeps:  email is required, unique, and stored in lowercase.
(The app checks that the email's domain is the company's domain: Postgres can't compare across tables
in a CHECK.)

Run:   alembic upgrade head
Undo:  alembic downgrade 0006    (usernames come back as <name>_<id>; personal and company email
                                  both get the work email)
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade():
    op.add_column("users", sa.Column("email", sa.String(254), nullable=True))

    # 1. Active people: the email they already sign in with.
    op.execute("UPDATE users SET email = lower(company_email) WHERE company_email IS NOT NULL")
    # 2. Not activated yet: their invite address, when it's on the company's own domain.
    op.execute(
        """
        UPDATE users u SET email = lower(u.personal_email)
        FROM companies c
        WHERE u.email IS NULL AND c.id = u.company_id
          AND split_part(lower(u.personal_email), '@', 2) = c.domain
        """
    )
    # 3. Anyone still without one is an unactivated invite to an outside address: remove it.
    #    Their codes and links go with them (ON DELETE CASCADE).
    bind = op.get_bind()
    stuck = bind.execute(sa.text("SELECT count(*) FROM users WHERE email IS NULL AND is_active")).scalar()
    if stuck:
        raise RuntimeError(f"{stuck} active user(s) have no company email; fix them by hand before migrating")
    op.execute("DELETE FROM users WHERE email IS NULL AND NOT is_active")

    op.alter_column("users", "email", nullable=False)
    op.create_unique_constraint("users_email_key", "users", ["email"])
    op.create_check_constraint("users_email_lowercase", "users", "email = lower(email)")

    op.drop_column("users", "company_email")
    op.drop_column("users", "personal_email")
    op.drop_column("users", "username")


def downgrade():
    op.add_column("users", sa.Column("username", sa.String(50), nullable=True))
    op.add_column("users", sa.Column("personal_email", sa.String(254), nullable=True))
    op.add_column("users", sa.Column("company_email", sa.String(254), nullable=True))
    op.execute(
        """
        UPDATE users SET
            username = left(regexp_replace(split_part(email, '@', 1), '[^a-z0-9._]', '', 'g'), 40) || '_' || id,
            personal_email = email,
            company_email = CASE WHEN is_active THEN email END
        """
    )
    op.alter_column("users", "username", nullable=False)
    op.alter_column("users", "personal_email", nullable=False)
    op.create_unique_constraint("users_username_key", "users", ["username"])
    op.create_unique_constraint("users_personal_email_key", "users", ["personal_email"])
    op.create_unique_constraint("users_company_email_key", "users", ["company_email"])
    op.drop_constraint("users_email_lowercase", "users", type_="check")
    op.drop_constraint("users_email_key", "users", type_="unique")
    op.drop_column("users", "email")
