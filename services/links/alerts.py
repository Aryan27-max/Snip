"""The per-link limit alert (PRD section 9: "same short code, all IPs, 5,000 / min → 429; Coordinator sees an
alert"). Migration 0015's link_alerts.

The redirect calls link_over_limit() once, on the first refused request of a minute (the shared counter says
exactly which request that is, even with several API processes). One row per link per minute: a second call
for the same minute adds nothing. Only the link's workspace coordinators can read the rows (row-level
security); GET /links/alerts lists the last day's.

A link that's this busy is either a campaign going very well or someone hammering it; either way the
coordinator should know, because real visitors are being refused until the minute ends.

Phase 20: a new alert also puts a link.spike event in the outbox, in the same transaction, so the owner and the
workspace's coordinators get a notice (and an email, by default). At most once an hour per link: a link hammered
for an afternoon makes one notice, not one a minute. (The PRD's "over 5× its normal rate" needs a normal rate per
link, which Snip doesn't keep; here a spike is the 5,000-clicks-a-minute limit being hit.)
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database import db as database
from database.models import Link, LinkAlert
from database.tenant import SYSTEM, apply_context
from middleware.logs import get_logger
from services import rate_limit
from services.messaging import outbox
from services.links.links import link_label

log = get_logger("services.links.alerts")

SPIKE_QUIET = timedelta(hours=1)  # after a link.spike for a link, the next one at least this much later


async def link_over_limit(link_id: int, company_id: int, rule: rate_limit.Rule) -> None:
    """Never raises: the visitor already has their 429, whatever happens here."""
    start = int(rate_limit._now() // rule.window * rule.window)  # the limiter's own minute
    minute = datetime.fromtimestamp(start, timezone.utc)
    try:
        async with database.engine.begin() as connection:
            await apply_context(connection, company_id, None, SYSTEM)  # only the system writes alerts
            told_lately = await connection.scalar(select(func.count()).select_from(LinkAlert).where(
                LinkAlert.link_id == link_id, LinkAlert.window_start >= minute - SPIKE_QUIET, LinkAlert.window_start < minute))
            added = await connection.execute(
                pg_insert(LinkAlert)
                .values(link_id=link_id, company_id=company_id, kind="code_limit", window_start=minute)
                .on_conflict_do_nothing(constraint="link_alerts_once_a_minute")
                .returning(LinkAlert.id)
            )
            if added.first() is not None and not told_lately:  # a new alert, and none in the hour before it
                link = (await connection.execute(select(Link.code, Link.title, Link.owner_id, Link.workspace_id)
                                                 .where(Link.id == link_id))).one_or_none()
                if link is not None:
                    await outbox.emit(connection, "link.spike", company_id, {
                        "actor_id": None, "target": f"link:{link_id}", "link_id": link_id, "code": link.code,
                        "label": link_label(link.code, link.title),
                        "owner_id": link.owner_id, "workspace_id": link.workspace_id, "minute": minute.isoformat(),
                        "limit_per_minute": rule.limit,
                    })
    except Exception as exc:
        log.error("Couldn't save the limit alert for link %s: %r", link_id, exc)
