"""Idempotency-Key: send the same request twice, get one result (Phase 18; PRD FR-ID2, AC23).

A client that isn't sure its POST arrived (the network timed out, someone double-clicked) sends it again with
the same header:

    POST /links
    Idempotency-Key: 6f1c2a9e-…          any 1–255 visible characters; a new UUID per thing you mean to create

What happens, inside the route's own transaction:

    1. claim(): INSERT the key (person, endpoint, key, hash of the body)
         new key                        → go ahead and create the link
         key already used, same body    → return the first response again (header Idempotent-Replayed: true);
                                          nothing is created
         key already used, other body   → 422 IDEMPOTENCY_KEY_REUSED (a client bug: one key, two requests)
         the same key, at the same moment → this request waits for the first one's COMMIT, then replays it
    2. the route creates the link, then remember() stores its response in the key's row
    3. COMMIT: the link and the key are saved together, or neither is. A request that fails (4xx, 5xx) leaves
       no key behind, so the client may simply try again with the same key.

Keys last IDEMPOTENCY_HOURS (24); after that the same key works as a new one, and the clean-up job deletes them.
Keys are per person and per endpoint: nobody can replay someone else's response.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import IdempotencyKey, User
from middleware.errors import AppError

HEADER = "Idempotency-Key"
REPLAYED = "Idempotent-Replayed"
KEY_SHAPE = re.compile(r"^[!-~]{1,255}$")  # visible ASCII, no spaces (the table checks the same)


@dataclass(frozen=True)
class Claim:
    """This request owns the key: the route goes ahead, then calls remember()."""

    user_id: int
    endpoint: str
    key: str


def request_hash(body: BaseModel) -> str:
    """The same request always gives the same hash, however its JSON was spaced or ordered."""
    canonical = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


async def claim(db: AsyncSession, request: Request, user: User, endpoint: str, body: BaseModel) -> Claim | JSONResponse | None:
    """None: no header, carry on as usual. A Claim: a new key, carry on and remember() the response.
    A JSONResponse: this key was already used for this request; return it as it is."""
    key = request.headers.get(HEADER)
    if key is None:
        return None
    if not KEY_SHAPE.match(key):
        raise AppError(400, "IDEMPOTENCY_KEY_INVALID", f"{HEADER} must be 1–255 visible characters, without spaces.")

    wanted = request_hash(body)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=config.IDEMPOTENCY_HOURS)
    fresh = {"request_hash": wanted, "status_code": None, "response": None, "created_at": now, "expires_at": expires}
    # Insert the key; if it exists but has expired, take it over. If another request is inserting the same
    # key right now, Postgres makes this wait until that one commits (then: conflict) or rolls back (then: ours).
    taken = await db.execute(
        insert(IdempotencyKey)
        .values(user_id=user.id, company_id=user.company_id, endpoint=endpoint, key=key, **fresh)
        .on_conflict_do_update(index_elements=["user_id", "endpoint", "key"], set_=fresh,
                               where=IdempotencyKey.expires_at <= now)
        .returning(IdempotencyKey.key)
    )
    if taken.first() is not None:
        return Claim(user.id, endpoint, key)

    first = await db.scalar(select(IdempotencyKey).where(IdempotencyKey.user_id == user.id, IdempotencyKey.endpoint == endpoint,
                                                         IdempotencyKey.key == key))
    if first.request_hash != wanted:
        raise AppError(422, "IDEMPOTENCY_KEY_REUSED",
                       f"This {HEADER} was already used for a different request. Use a new key for a new request.")
    if first.response is None:  # can't normally happen: the response is saved in the same transaction
        raise AppError(409, "IDEMPOTENCY_KEY_IN_USE", "A request with this key is still being handled. Try again in a moment.")
    return JSONResponse(status_code=first.status_code, content=first.response, headers={REPLAYED: "true"})


async def remember(db: AsyncSession, claimed: Claim | None, status_code: int, response) -> None:
    """Stores the response with the key, in the caller's transaction (it commits both together)."""
    if claimed is None:
        return
    await db.execute(update(IdempotencyKey)
                     .where(IdempotencyKey.user_id == claimed.user_id, IdempotencyKey.endpoint == claimed.endpoint,
                            IdempotencyKey.key == claimed.key)
                     .values(status_code=status_code, response=jsonable_encoder(response)))


async def forget_expired(db: AsyncSession, now: datetime | None = None) -> int:
    """The clean-up job: deletes this company's expired keys (run as "system" in each company)."""
    cutoff = now or datetime.now(timezone.utc)
    return (await db.execute(delete(IdempotencyKey).where(IdempotencyKey.expires_at <= cutoff))).rowcount
