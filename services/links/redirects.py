"""The public redirect's lookup: which link does snip.to/<code> mean? (PRD v1.1 section 9, FR-R1–R3, AC8)

The route (routes/links/redirects.py) does, for every GET /<code>:
    1. rate limit     the visitor's IP (300/min) and the code (5,000/min), in one limiter call
    2. find(code)     this file: Trash → 410, unknown → 404
    3. record click   services/links/clicks.py (not for HEAD; bots are saved as bots)
    4. 302 Found      Location: destination, Cache-Control: private, max-age=90 (never 301: FR-R2)

REDIRECT_MODE decides where find() looks:
    postgres  Module 2, on purpose: Postgres every time. snip_link_by_code() (migration 0014) finds the link
              before we know its company; it uses the unique index on lower(code).
    redis     Module 3: the answer is cached in Redis, so a cached click costs one Redis round trip and no
              Postgres at all. A miss asks Postgres and saves the answer.

Codes match whatever the case: /Diwali-Mix opens diwali-mix (look-alike codes can't exist, migration 0013).

The cache, and how it stays right (AC8: after an edit, the very next request gets the new destination):
    link:<code>      the answer, as JSON {"id", "company", "to", "trash"}, or "none" for an unknown code.
                     Kept 5 minutes (an unknown code: 1 minute).
    link-gen:<code>  a counter that goes up by 1 every time the link changes.
Every change to a link (create, edit, Trash, restore, erase) calls forget(code) after its commit: counter + 1,
then the answer is deleted. A lookup that missed reads the counter BEFORE asking Postgres, and saves its
answer only if the counter hasn't moved since (FILL, a small Lua script: Redis runs it in one go).
Without that check, a lookup that read the old destination just before an edit could save it just after the
edit's delete, and the old destination would be served for 5 minutes.

If Redis is down or slower than REDIS_TIMEOUT_MS (100 ms), find() quietly asks Postgres instead.
"""

import asyncio
import json
from dataclasses import dataclass

from sqlalchemy import text

import config
from database import db as database
from database.redis import redis
from database.tenant import SYSTEM, apply_context
from middleware.logs import get_logger

log = get_logger("services.links.redirects")

LIVE_SECONDS = 300  # a cached answer for a link (live or in Trash)
MISSING_SECONDS = 60  # a cached "no such code": shields Postgres from someone trying codes at random
GENERATION_SECONDS = 3600  # the change counter only has to outlive a lookup in progress (milliseconds)

FIND = text("SELECT id, company_id, destination, in_trash FROM snip_link_by_code(:code)")

FILL = """
-- KEYS[1] link:<code>   KEYS[2] link-gen:<code>
-- ARGV[1] the counter as it was before Postgres was asked ('' if it wasn't set), ARGV[2] the answer, ARGV[3] seconds
if (redis.call('GET', KEYS[2]) or '') == ARGV[1] then
  return redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
end
return false
"""


@dataclass(frozen=True)
class Target:
    """What a code points to."""

    link_id: int
    company_id: int
    destination: str
    in_trash: bool


def _answer_key(code: str) -> str:
    return f"link:{code}"


def _generation_key(code: str) -> str:
    return f"link-gen:{code}"


async def find(code: str) -> Target | None:
    """The link this code means, or None. Raises only if Postgres can't be reached (and the answer wasn't cached)."""
    code = code.lower()
    if config.REDIRECT_MODE == "redis":
        return await _find_cached(code)
    return await _from_postgres(code)


async def _from_postgres(code: str) -> Target | None:
    # AUTOCOMMIT: a single read needs no transaction, so this is one round trip (no BEGIN, no ROLLBACK).
    async with database.engine.execution_options(isolation_level="AUTOCOMMIT").connect() as connection:
        row = (await connection.execute(FIND, {"code": code})).first()
    return Target(row.id, row.company_id, row.destination, row.in_trash) if row else None


async def _find_cached(code: str) -> Target | None:
    r = redis()
    try:
        async with asyncio.timeout(config.REDIS_TIMEOUT_MS / 1000):
            cached, generation = await r.mget(_answer_key(code), _generation_key(code))  # both in one round trip
    except Exception as exc:
        log.warning("Link cache unavailable (%r): asking Postgres", exc)
        return await _from_postgres(code)
    if cached is not None:
        return _decode(cached)

    target = await _from_postgres(code)
    seconds = MISSING_SECONDS if target is None else LIVE_SECONDS
    try:
        async with asyncio.timeout(config.REDIS_TIMEOUT_MS / 1000):
            await r.eval(FILL, 2, _answer_key(code), _generation_key(code), generation or "", _encode(target), seconds)
    except Exception as exc:  # not cached this time: the next click asks Postgres again
        log.warning("Couldn't cache link code %r (%r)", code, exc)
    return target


async def find_explained(code: str) -> tuple[Target | None, str]:
    """For "Test the redirect": the same answer as find(), and where it came from ("redis" or "postgres").
    It only reads: a test run never fills the cache. Raises only if Postgres can't be reached."""
    code = code.lower()
    if config.REDIRECT_MODE == "redis":
        try:
            async with asyncio.timeout(config.REDIS_TIMEOUT_MS / 1000):
                cached = await redis().get(_answer_key(code))
            if cached is not None:
                return _decode(cached), "redis"
        except Exception as exc:
            log.warning("Link cache unavailable for a redirect test (%r)", exc)
    return await _from_postgres(code), "postgres"


async def forget(*codes: str) -> None:
    """Call after a change to these links is COMMITTED: the next redirect asks Postgres. Never raises.
    Called in both modes, so switching REDIRECT_MODE back to redis never finds an old answer."""
    if not codes:
        return
    try:
        async with asyncio.timeout(config.REDIS_TIMEOUT_MS / 1000):
            async with redis().pipeline(transaction=True) as pipe:
                for code in codes:
                    code = code.lower()
                    pipe.incr(_generation_key(code))
                    pipe.expire(_generation_key(code), GENERATION_SECONDS)
                    pipe.delete(_answer_key(code))
                await pipe.execute()
    except Exception as exc:
        log.warning("Couldn't clear the link cache for %s (%r): it can be up to %d s out of date", ", ".join(codes), exc, LIVE_SECONDS)


def _encode(target: Target | None) -> str:
    if target is None:
        return "none"
    return json.dumps({"id": target.link_id, "company": target.company_id, "to": target.destination, "trash": target.in_trash})


def _decode(value: str) -> Target | None:
    if value == "none":
        return None
    data = json.loads(value)
    return Target(data["id"], data["company"], data["to"], data["trash"])


async def company_of(company_id: int) -> tuple[str, str]:
    """(name, email domain) of the company that made a link, for the preview page (FR-R4)."""
    async with database.engine.begin() as connection:
        await apply_context(connection, company_id, None, SYSTEM)
        row = (await connection.execute(text("SELECT name, domain FROM companies WHERE id = :id"), {"id": company_id})).one()
    return row.name, row.domain
