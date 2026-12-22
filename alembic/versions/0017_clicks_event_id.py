"""clicks.event_id replaces clicks.queue_id: clicks now travel through Kafka, not a Redis Stream (Phase 16).

    clicks.event_id   the click's ULID, made once by the redirect and carried in its Kafka message

Kafka delivers a message at least once: after a crash between "saved in Postgres" and "told Kafka how far we
got", the click writer reads the same clicks again. event_id is unique, and the writer inserts with
ON CONFLICT (event_id) DO NOTHING, so the second save adds nothing: exactly one row per click (AC15, AC16).

queue_id (the Redis Stream's entry id, migration 0014) is dropped with its index; the clicks it was set on
keep every other column. Clicks saved straight to Postgres (postgres mode) have no event_id.

Run:   alembic upgrade head
Undo:  alembic downgrade 0016   (brings queue_id back, empty)
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"


def upgrade():
    op.add_column("clicks", sa.Column("event_id", sa.String(26)))
    op.create_check_constraint("clicks_event_id_is_ulid", "clicks", "event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'")
    op.execute("CREATE UNIQUE INDEX clicks_event_key ON clicks (event_id) WHERE event_id IS NOT NULL")
    op.execute("DROP INDEX clicks_queue_key")
    op.drop_column("clicks", "queue_id")


def downgrade():
    op.add_column("clicks", sa.Column("queue_id", sa.String(30)))
    op.execute("CREATE UNIQUE INDEX clicks_queue_key ON clicks (queue_id) WHERE queue_id IS NOT NULL")
    op.execute("DROP INDEX clicks_event_key")
    op.drop_constraint("clicks_event_id_is_ulid", "clicks")
    op.drop_column("clicks", "event_id")
