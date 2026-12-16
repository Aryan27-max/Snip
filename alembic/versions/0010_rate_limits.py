"""Rate limits: the counters table (PRD v1.1 section 11, FR-RL1 and FR-RL5).

    rate_limits(key, window_start, hits)   PRIMARY KEY (key, window_start)

One row per counter per fixed window, e.g.
    key = 'email:riya@acme.in'   window_start = 10:15:00   hits = 3     (a 15-minute window)
    key = 'ip:49.36.10.7'        window_start = 10:21:00   hits = 301   (a 1-minute window)

Every check is ONE statement:  INSERT … ON CONFLICT (key, window_start) DO UPDATE SET hits = hits + 1 RETURNING hits
All endpoints share this one table on purpose, so the load test shows the contention (row locks on a hot
key, dead tuples from the updates). With RATE_LIMIT_BACKEND=redis the counters live in Redis instead and
this table stays empty.

No other index: the cleanup job (every 5 minutes) deletes old windows, so the table stays small, and each
extra index would be one more write on the hot path.

Run:   alembic upgrade head
Undo:  alembic downgrade 0009     (only counters are lost; they're rebuilt by the next requests)
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"


def upgrade():
    op.create_table(
        "rate_limits",
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hits", sa.Integer, nullable=False, server_default="1"),
        sa.PrimaryKeyConstraint("key", "window_start", name="rate_limits_pkey"),
        sa.CheckConstraint("hits > 0", name="rate_limits_hits_positive"),
    )


def downgrade():
    op.drop_table("rate_limits")
