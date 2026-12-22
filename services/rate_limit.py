"""Rate limits (PRD v1.1 section 11, FR-RL1 to FR-RL5).

A RULE says how many requests one key may make per window (a sliding window, below):

    rule            key                       limit           on failure of the counter store
    AUTH_EMAIL      email:<work email>        5 / 15 min      refuse (sign-in must not go unguarded)
    AUTH_IP         auth-ip:<client IP>       20 / 15 min     refuse
    USER            user:<id>                 120 / min       let through (they're signed in already)
    REDIRECT_IP     ip:<client IP>            300 / min       let through (a short link must keep working)
    REDIRECT_CODE   code:<short code>         5,000 / min     let through

AUTH_* guard sign-in, code requests and forgot password: the email AND the IP are counted, so one person
can't be guessed at from many places and one place can't try many people. USER is checked on every
signed-in request. The REDIRECT_* rules are used by the public redirect (routes/links/redirects.py).

Several keys checked together (email + IP, or IP + code) are counted in ONE round trip: one statement in
Postgres, one pipeline in Redis. So a click still costs one limiter call, as in the PRD's redirect flow.

SLIDING WINDOW: time is still cut into blocks (10:21:00–10:22:00 …) with one counter each, but a check
looks at the LAST 60 SECONDS, not just the current block. It adds this block's count to the share of the
previous block's count that falls inside those 60 seconds:

    at 10:22:15 (a quarter into the block):  estimate = this block + previous block × 3/4

So the counters still cost one row (or key) per block, and a burst at :59 is still remembered at :00. A plain
fixed window forgot it at :00: the load test passed 600 requests in 4 seconds against a 300/min limit.
The estimate assumes the previous block's requests were spread evenly; that's close enough for a limit.

Two places to keep the counters (RATE_LIMIT_BACKEND), the same rules either way:
    postgres → INSERT … ON CONFLICT … DO UPDATE SET hits = hits + 1, and read the previous block's row,
               in ONE statement (table rate_limits)
    redis    → INCR rl:<key>:<block start> and GET the previous block's key, in one pipeline; keys expire
               after two blocks

A check that errors or takes longer than RATE_LIMIT_TIMEOUT_MS (100 ms) follows the rule's fail_open. Every
request let through unchecked is counted ("limit_checks_skipped" on /health) and logged, at most once a
second: under load the load test saw 41–71% of redirects skip the limit, and no one could see it.
Answers carry RateLimit-Limit and RateLimit-Remaining headers, and a 429 also carries Retry-After (main.py).

Every request is counted, even a refused one: the 301st redirect in a minute leaves hits = 301 (AC10). So
someone who keeps going past the limit keeps their estimate high, and waits longer.
"""

import asyncio
import ipaddress
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy import text

import config
from database import db as database
from database.redis import redis
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.rate_limit")


@dataclass(frozen=True)
class Rule:
    prefix: str  # the start of the key: "email", "ip" …
    limit: int  # requests allowed per window
    window: int  # seconds
    fail_open: bool  # if the counter can't be checked: True = let the request through, False = refuse it


AUTH_EMAIL = Rule("email", 5, 15 * 60, fail_open=False)
AUTH_IP = Rule("auth-ip", 20, 15 * 60, fail_open=False)
USER = Rule("user", 120, 60, fail_open=True)
REDIRECT_IP = Rule("ip", 300, 60, fail_open=True)
REDIRECT_CODE = Rule("code", 5000, 60, fail_open=True)
# "Test the redirect" makes OUR server fetch a destination someone typed: per user, and refused (not let
# through) if it can't be counted, so Snip can't be turned into a tool that hammers other websites.
REDIRECT_TEST = Rule("redirect-test", 10, 60, fail_open=False)

LONGEST_WINDOW = max(rule.window for rule in (AUTH_EMAIL, AUTH_IP, USER, REDIRECT_IP, REDIRECT_CODE))
KEEP_SECONDS = 2 * LONGEST_WINDOW  # a block is still read while it's the "previous" one: clean-up keeps two

# Checks the store couldn't answer, since this API process started (shown on /health, like clicks_lost).
# "skipped": let through unchecked (fail_open rules); "refused": answered 503 (sign-in rules).
COUNTS = {"skipped": 0, "refused": 0}


@dataclass(frozen=True)
class Decision:
    """The result of one check."""

    rule: Rule
    hits: int  # requests in the last window (the sliding estimate), this one included
    reset_after: int  # allowed: seconds until this block ends · refused: seconds until a request fits again
    checked: bool = True  # False: the store failed and fail_open let the request through

    @property
    def allowed(self) -> bool:
        return self.hits <= self.rule.limit

    @property
    def remaining(self) -> int:
        return max(0, self.rule.limit - self.hits)


def _now() -> float:
    """Seconds since 1970. One place, so the tests can move the clock to the next window."""
    return time.time()


# ---------- The two backends: each adds 1 to every key's current block, and reads its previous block ----------
# items: [(key, block start in seconds, window length in seconds), …]. They return [(this block, previous
# block), …] in the same order.


async def _count_in_postgres(items: list[tuple[str, int, int]]) -> list[tuple[int, int]]:
    # ONE statement for every key: the upsert of this block's rows, and a read of the previous blocks' rows.
    #   WITH want(key, block, previous) AS (VALUES …),
    #        up AS (INSERT … SELECT … FROM want ON CONFLICT … DO UPDATE SET hits = hits + 1 RETURNING key, hits)
    #   SELECT up.key, up.hits, previous.hits FROM up JOIN want … LEFT JOIN rate_limits previous …
    # Its own short transaction (not the route's), so the row locks are held for one statement only.
    rows = ", ".join(f"(CAST(:key{i} AS text), CAST(:start{i} AS timestamptz), CAST(:prev{i} AS timestamptz))"
                     for i in range(len(items)))
    statement = text(
        f"WITH want(key, block, previous) AS (VALUES {rows}), "
        "up AS (INSERT INTO rate_limits (key, window_start, hits) SELECT key, block, 1 FROM want "
        "       ON CONFLICT (key, window_start) DO UPDATE SET hits = rate_limits.hits + 1 RETURNING key, hits) "
        "SELECT up.key, up.hits, COALESCE(previous.hits, 0) FROM up JOIN want ON want.key = up.key "
        "LEFT JOIN rate_limits previous ON previous.key = want.key AND previous.window_start = want.previous"
    )
    params = {}
    for i, (key, block, window) in enumerate(items):
        params[f"key{i}"] = key
        params[f"start{i}"] = datetime.fromtimestamp(block, timezone.utc)
        params[f"prev{i}"] = datetime.fromtimestamp(block - window, timezone.utc)
    async with database.engine.begin() as connection:  # read at call time: the tests swap the engine
        await connection.execute(text(f"SET LOCAL statement_timeout = {int(config.RATE_LIMIT_TIMEOUT_MS)}"))
        found = {key: (hits, previous) for key, hits, previous in await connection.execute(statement, params)}
    return [found[key] for key, _, _ in items]  # the answer's order isn't promised: match by key


async def _count_in_redis(items: list[tuple[str, int, int]]) -> list[tuple[int, int]]:
    async with redis().pipeline(transaction=True) as pipe:  # every command in one round trip
        for key, block, window in items:
            name = f"rl:{key}:{block}"
            pipe.incr(name)
            # Kept for two blocks (it's read as the previous one), plus a minute's grace for clock skew.
            pipe.expire(name, 2 * window + 60, nx=True)  # nx: set once, when the key is new
            pipe.get(f"rl:{key}:{block - window}")
        results = await pipe.execute()
    # Three answers per key: INCR's, EXPIRE's, GET's.
    return [(int(results[i]), int(results[i + 2] or 0)) for i in range(0, len(results), 3)]


def _estimate(this_block: int, previous: int, elapsed: float, window: int) -> int:
    """Requests in the last `window` seconds: all of this block, and the part of the previous block that is
    still inside them. Rounded down, so a request is never refused because of rounding."""
    return this_block + math.floor(previous * (window - elapsed) / window)


def _retry_after(this_block: int, previous: int, elapsed: float, rule: Rule) -> int:
    """Seconds until one more request fits under the limit, if no more come in meanwhile."""
    window, room = rule.window, rule.limit - 1  # the next request must leave the estimate at or under the limit
    if this_block <= room:
        # Wait for enough of the previous block to slide out: this_block + previous × (window − t) / window ≤ room
        t = window * (1 - (room - this_block) / previous) if previous else elapsed
        return max(1, math.ceil(t - elapsed))
    # This block alone is too many: wait for the next block, where it becomes the previous one and slides out.
    t = window * (1 - room / this_block) if room > 0 else window
    return max(1, math.ceil(window - elapsed + t))


@dataclass
class _Flush:
    loop: asyncio.AbstractEventLoop
    handle: asyncio.TimerHandle


_unchecked = {"skipped": 0, "refused": 0, "names": "", "error": None, "flush": None}


def _note_failure(names: str, exc: Exception, let_through: bool) -> None:
    """Counts a check the store couldn't answer, and logs them: one line per second at most, with how many.
    (One warning per request made the load test's API write 87,000 lines a minute, which itself costs CPU.)"""
    kind = "skipped" if let_through else "refused"
    COUNTS[kind] += 1
    _unchecked[kind] += 1
    _unchecked["names"], _unchecked["error"] = names, exc
    loop = asyncio.get_running_loop()
    flush = _unchecked["flush"]
    if flush is None or flush.loop is not loop:  # none yet, or left on a loop that has ended (asyncio.run)
        _unchecked["flush"] = _Flush(loop, loop.call_later(1.0, _log_failures))


def _log_failures() -> None:
    skipped, refused = _unchecked["skipped"], _unchecked["refused"]
    _unchecked.update(skipped=0, refused=0, flush=None)
    log.warning("Rate limit %s couldn't be checked (%s): %r · in the last second %d let through unchecked, "
                "%d refused · since start %d let through, %d refused",
                _unchecked["names"], config.RATE_LIMIT_BACKEND, _unchecked["error"], skipped, refused,
                COUNTS["skipped"], COUNTS["refused"])


async def check_all(*checks: tuple[Rule, str]) -> list[Decision]:
    """Counts one request against every (rule, value) pair (value: an email, IP, user id or code), in one
    round trip. If the store fails or is too slow: when every rule is fail_open, unchecked decisions that let
    the request through; otherwise 503 RATE_LIMIT_UNAVAILABLE."""
    now = _now()
    items, elapsed = [], []
    for rule, value in checks:
        block = int(now // rule.window * rule.window)
        elapsed.append(now - block)  # how far into its block we are
        items.append((f"{rule.prefix}:{value}"[:200], block, rule.window))
    count = _count_in_redis if config.RATE_LIMIT_BACKEND == "redis" else _count_in_postgres
    try:
        async with asyncio.timeout(config.RATE_LIMIT_TIMEOUT_MS / 1000):
            counts = await count(items)
    except Exception as exc:  # down, too slow, or any other surprise
        let_through = all(rule.fail_open for rule, _ in checks)
        _note_failure(", ".join(rule.prefix for rule, _ in checks), exc, let_through)
        if let_through:
            return [Decision(rule, hits=0, reset_after=max(1, math.ceil(rule.window - e)), checked=False)
                    for (rule, _), e in zip(checks, elapsed)]
        raise AppError(503, "RATE_LIMIT_UNAVAILABLE", "We can't check sign-in limits right now. Please try again in a minute.") from exc
    decisions = []
    for (rule, _), (this_block, previous), e in zip(checks, counts, elapsed):
        hits = _estimate(this_block, previous, e, rule.window)
        wait = max(1, math.ceil(rule.window - e)) if hits <= rule.limit else _retry_after(this_block, previous, e, rule)
        decisions.append(Decision(rule, hits=hits, reset_after=wait))
    return decisions


async def peek(rule: Rule, value: str) -> int | None:
    """How many requests the last window holds (the same sliding estimate a check uses), WITHOUT adding one.
    None if the store can't be read. For "Test the redirect" (Phase 11): it shows the visitor's counter but
    must not use up their limit."""
    now = _now()
    block = int(now // rule.window * rule.window)
    key = f"{rule.prefix}:{value}"[:200]
    try:
        async with asyncio.timeout(config.RATE_LIMIT_TIMEOUT_MS / 1000):
            if config.RATE_LIMIT_BACKEND == "redis":
                this_block, previous = await redis().mget(f"rl:{key}:{block}", f"rl:{key}:{block - rule.window}")
            else:
                async with database.engine.connect() as connection:
                    rows = dict((await connection.execute(
                        text("SELECT window_start, hits FROM rate_limits WHERE key = :key AND window_start IN (:start, :prev)"),
                        {"key": key, "start": datetime.fromtimestamp(block, timezone.utc),
                         "prev": datetime.fromtimestamp(block - rule.window, timezone.utc)},
                    )).all())
                this_block = rows.get(datetime.fromtimestamp(block, timezone.utc))
                previous = rows.get(datetime.fromtimestamp(block - rule.window, timezone.utc))
    except Exception as exc:
        log.warning("Rate limit %s couldn't be read (%s): %r", rule.prefix, config.RATE_LIMIT_BACKEND, exc)
        return None
    return _estimate(int(this_block or 0), int(previous or 0), now - block, rule.window)


async def check(rule: Rule, value: str) -> Decision:
    """check_all for a single rule."""
    return (await check_all((rule, value)))[0]


def tightest(decisions: list[Decision]) -> Decision:
    """The decision closest to its limit: the one whose numbers go in the RateLimit-* headers."""
    return min(decisions, key=lambda d: (d.remaining, -d.reset_after))


async def enforce(request: Request, *checks: tuple[Rule, str]) -> None:
    """Checks every (rule, value) pair; raises 429 TOO_MANY_REQUESTS if any is over its limit.
    The tightest result is kept on request.state, and main.py turns it into RateLimit-* headers."""
    decisions = await check_all(*checks)
    request.state.rate_limit = tightest(decisions)
    over = [d for d in decisions if not d.allowed]
    if over:
        wait = max(d.reset_after for d in over)
        log.info("Rate limit hit on %s %s: %s", request.method, request.url.path, ", ".join(d.rule.prefix for d in over))
        raise AppError(429, "TOO_MANY_REQUESTS", f"Too many attempts. Please wait {_in_words(wait)} and try again.",
                       headers={"Retry-After": str(wait)})


async def limit_auth(request: Request, email: str) -> None:
    """Sign-in, code requests and forgot password: 5 per 15 minutes per email, 20 per IP.
    Counted whether or not the email has an account, so a 429 tells a stranger nothing."""
    await enforce(request, (AUTH_EMAIL, email.strip().lower()), (AUTH_IP, client_ip(request)))


def _in_words(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} seconds"
    return f"{math.ceil(seconds / 60)} minutes"


# ---------- Who is asking: the client IP (PRD FR-RL2) ----------


def client_ip(request: Request) -> str:
    """The visitor's address, as the key for IP limits.

    The socket address is the one that can't be faked. Only when it is one of OUR proxies (the Next.js
    frontend, TRUSTED_PROXIES) do we read X-Forwarded-For: from the right, the first address that isn't
    one of our proxies is the one our proxy saw. Anything further left the visitor could have written.

    Deployment note: the Next.js proxy fills X-Forwarded-For only when it's MISSING (it doesn't append). So
    Next.js must sit behind an edge proxy that appends the real address (ngrok, nginx, Caddy, a cloud load
    balancer); exposed directly, a visitor could send any X-Forwarded-For and dodge the per-IP limits (the
    per-email limit still holds). Locally that's handy: a load test can act as many IPs by sending the header."""
    address = request.client.host if request.client else ""
    if address in config.TRUSTED_PROXIES:
        forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
        for hop in reversed(forwarded):
            if hop not in config.TRUSTED_PROXIES:
                address = hop
                break
    return ip_key(address)


def ip_key(address: str) -> str:
    """IPv4 as it is. IPv6 as its /64 block: one phone or home usually gets a whole /64, so counting single
    IPv6 addresses would let one device use millions of them."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address or "unknown"
    if ip.version == 6 and ip.ipv4_mapped:
        return str(ip.ipv4_mapped)  # ::ffff:1.2.3.4 is just 1.2.3.4
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)
