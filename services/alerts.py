"""The per-link limit alert (PRD section 9: "same short code, all IPs, 5,000 / min → 429; Coordinator sees an
alert"). Migration 0015's link_alerts.

The redirect calls link_over_limit() once, on the first refused request of a minute (the shared counter says
exactly which request that is, even with several API processes). One row per link per minute: a second call
for the same minute adds nothing. Only the link's workspace coordinators can read the rows (row-level
security); GET /links/alerts lists the last day's.

A link that's this busy is either a campaign going very well or someone hammering it; either way the
coordinator should know, because real visitors are being refused until the minute ends.
"""

from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert as pg_insert

from database import db as database
from database.models import LinkAlert
from database.tenant import SYSTEM, apply_context
from middleware.logs import get_logger
from services import rate_limit

log = get_logger("services.alerts")


async def link_over_limit(link_id: int, company_id: int, rule: rate_limit.Rule) -> None:
    """Never raises: the visitor already has their 429, whatever happens here."""
    start = int(rate_limit._now() // rule.window * rule.window)  # the limiter's own minute
    try:
        async with database.engine.begin() as connection:
            await apply_context(connection, company_id, None, SYSTEM)  # only the system writes alerts
            await connection.execute(
                pg_insert(LinkAlert)
                .values(link_id=link_id, company_id=company_id, kind="code_limit",
                        window_start=datetime.fromtimestamp(start, timezone.utc))
                .on_conflict_do_nothing(constraint="link_alerts_once_a_minute")
            )
    except Exception as exc:
        log.error("Couldn't save the limit alert for link %s: %r", link_id, exc)
