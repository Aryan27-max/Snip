"""Clicks (PRD v1.1 section 9, FR-R5–R7; the data model's "clicks") and the public redirect's lookup.

    clicks   id, company_id, link_id, at, referrer, device, country, ip_hash, is_bot, queue_id

One row per visit to a short link (GET only: HEAD requests aren't saved, FR-R7). Preview bots (WhatsApp,
Slack, Facebook …) still get their 302 and are saved with is_bot = true, so the counts can leave them out.

Privacy: the visitor's IP address is never stored. ip_hash is an HMAC of it made with the server's secret:
the same visitor gives the same hash (so unique visitors can be counted), but the hash can't be turned
back into the address without the secret.

queue_id is the click's id in the Redis queue (REDIRECT_MODE=redis). It's unique, so a click is saved once
even if the worker stops halfway through a batch and saves it again (AC9: one row per 302). Clicks saved
straight away (postgres mode, or when Redis is down) have none.

Who may do what (the policies below):
    see       anyone who can see the link (the links table's own rules decide), and the "system"
    add       only "system": the redirect and the worker save a click inside the link's company
    change    nobody: the app gets no UPDATE or DELETE on clicks. Erasing a link erases its clicks (CASCADE)

snip_link_by_code(code) is how the public redirect finds a link before it knows the company: with the
owner's rights it returns four things (id, company, destination, in Trash or not) for one exact code
(case aside: look-alikes can't exist, migration 0013). It can't list links or return anything else.

Run:   alembic upgrade head
Undo:  alembic downgrade 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"

APP_ROLE = "snip_app"
COMPANY = "company_id = snip_company()"

POLICIES = [
    # A click is visible when its link is: the subquery runs under the links table's own policies.
    ("read", "SELECT", f"{COMPANY} AND (snip_role() = 'system' OR EXISTS (SELECT 1 FROM links l WHERE l.id = clicks.link_id))", None),
    ("add", "INSERT", None, f"{COMPANY} AND snip_role() = 'system'"),
]

DEVICES = ("iOS", "Android", "Windows", "macOS", "Linux", "Other")

FUNCTIONS = [
    """CREATE FUNCTION snip_link_by_code(wanted text)
        RETURNS TABLE (id integer, company_id integer, destination varchar, in_trash boolean)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT l.id, l.company_id, l.destination, l.deleted_at IS NOT NULL
              FROM links l WHERE lower(l.code) = lower(wanted) $$""",
    "REVOKE ALL ON FUNCTION snip_link_by_code(text) FROM PUBLIC",
]


def upgrade():
    op.create_table(
        "clicks",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("company_id", sa.Integer, nullable=False, server_default=sa.text("snip_company()")),
        sa.Column("link_id", sa.Integer, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("referrer", sa.String(100), nullable=False, server_default="direct"),  # "instagram", "google", a host, "direct"
        sa.Column("device", sa.String(20), nullable=False, server_default="Other"),  # iOS, Android, Windows …
        sa.Column("country", sa.String(2)),  # from the proxy's country header (COUNTRY_HEADER), if any
        sa.Column("ip_hash", sa.String(32), nullable=False),
        sa.Column("is_bot", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("queue_id", sa.String(30)),  # the Redis Stream entry id, e.g. "1765701234567-0"
        # The link belongs to the click's company (as in migrations 0011–0013).
        sa.ForeignKeyConstraint(["link_id", "company_id"], ["links.id", "links.company_id"],
                                ondelete="CASCADE", name="clicks_link_same_company"),
        sa.CheckConstraint(f"device IN {DEVICES}", name="clicks_device_known"),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name="clicks_country_shape"),
        sa.CheckConstraint("ip_hash ~ '^[0-9a-f]{32}$'", name="clicks_ip_hash_shape"),  # a hash, never an address
    )
    op.create_index("clicks_link_idx", "clicks", ["link_id", "at"])  # a link's clicks over time (Phase 10 stats)
    op.execute("CREATE UNIQUE INDEX clicks_queue_key ON clicks (queue_id) WHERE queue_id IS NOT NULL")

    for statement in FUNCTIONS:
        op.execute(statement)

    op.execute(f"GRANT SELECT, INSERT ON clicks TO {APP_ROLE}")  # no UPDATE, no DELETE
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE clicks_id_seq TO {APP_ROLE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION snip_link_by_code(text) TO {APP_ROLE}")

    op.execute("ALTER TABLE clicks ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE clicks FORCE ROW LEVEL SECURITY")
    for name, command, using, check in POLICIES:
        sql = f"CREATE POLICY clicks_{name} ON clicks FOR {command} TO {APP_ROLE}"
        if using:
            sql += f" USING ({using})"
        if check:
            sql += f" WITH CHECK ({check})"
        op.execute(sql)


def downgrade():
    op.drop_table("clicks")
    op.execute("DROP FUNCTION snip_link_by_code(text)")
