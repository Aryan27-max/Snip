"""Deletes rows that can never be used again. Run by the worker (worker.py) every few minutes.

    sessions      past expires_at, or idle longer than SESSION_IDLE_MINUTES
    login_otps    past expires_at (codes)
    magic_links   reset links past expires_at  (expired INVITE links stay: the Users page shows them
                  as "expired" so the admin knows to resend)
    oauth_codes   Login with Snip's one-time codes past expires_at
    rate_limits   rate-limit windows that ended (Postgres backend; Redis keys expire by themselves)
    links         links in Trash for TRASH_DAYS (30): erased with their clicks and history; the redirect's
                  cache forgets their codes (410 becomes 404)

Nothing here is needed for safety (every check already looks at the time); it keeps the tables small.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, or_

import config
from database.db import SessionLocal
from database.models import Link, LoginOtp, MagicLink, OAuthCode, RateLimit, Session
from database.tenant import SYSTEM, company_ids, use_context
from services.rate_limit import KEEP_SECONDS
from services.redirects import forget


async def remove_expired() -> dict[str, int]:
    """Row-level security: the job sees one company at a time, as "system" inside it, like everything else
    the app does. Rate-limit counters aren't company data, so they're cleared once at the end."""
    now = datetime.now(timezone.utc)
    idle_since = now - timedelta(minutes=config.SESSION_IDLE_MINUTES)
    per_company = {
        "sessions": delete(Session).where(or_(Session.expires_at <= now, Session.last_seen_at <= idle_since)),
        "codes": delete(LoginOtp).where(LoginOtp.expires_at <= now),
        "reset_links": delete(MagicLink).where(MagicLink.purpose == "reset", MagicLink.expires_at <= now),
        "oauth_codes": delete(OAuthCode).where(OAuthCode.expires_at <= now),
    }
    # Links in Trash for TRASH_DAYS (30) are erased (PRD FR-L5). Only this job may erase links.
    erase = delete(Link).where(Link.deleted_at <= now - timedelta(days=config.TRASH_DAYS)).returning(Link.code)
    counts = dict.fromkeys([*per_company, "erased_links"], 0)
    erased: list[str] = []
    async with SessionLocal() as db:
        for company_id in await company_ids(db):
            await use_context(db, company_id, None, SYSTEM)
            for name, statement in per_company.items():
                counts[name] += (await db.execute(statement)).rowcount
            codes = list((await db.execute(erase)).scalars())
            await db.commit()  # one company at a time: short transactions
            counts["erased_links"] += len(codes)
            erased += codes
        # Rate-limit blocks no rule reads any more: a block is still read while it's the previous one, so
        # two of the longest (2 × 15 minutes) are kept. Redis expires its own.
        await use_context(db, None)
        old = delete(RateLimit).where(RateLimit.window_start < now - timedelta(seconds=KEEP_SECONDS))
        counts["rate_limits"] = (await db.execute(old)).rowcount
        await db.commit()
    await forget(*erased)
    return counts
