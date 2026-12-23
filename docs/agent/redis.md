# Redis

_Checked against commit `121692a` on 2026-12-23._

Redis is a fast layer in front of Postgres. It only holds what is small, hot and fine to lose: Postgres is always
the truth, and every key below rebuilds itself. Nothing in Redis is a secret, a session or a sign-in code: those
live in Postgres ([`database.md`](database.md)).

Code: `database/redis.py` (the connection), `services/links/redirects.py` (the link cache),
`services/rate_limit.py` (the limits), `services/admin/system_health.py` (System health) and `worker.py` (the
heartbeat).

## Which database

| Who | Redis database | Set by |
|---|---|---|
| Development | `0` | `REDIS_URL`, default `redis://127.0.0.1:6379/0` |
| Tests | `15`; emptied (`FLUSHDB`, that database only) before each test | `tests/conftest.py` |
| Load lab | `14` | `loadtest/env.py`, which refuses to run if it isn't |

## The connection

`redis()` gives one client per event loop (`database/redis.py`). The settings are short on purpose, because a slow
Redis must never hold a request up:

| Setting | Value |
|---|---|
| Pool | `BlockingConnectionPool`, up to `REDIS_MAX_CONNECTIONS` (500) per process; a request waits up to `REDIS_POOL_WAIT_MS` (100) for a free one |
| Socket | connect and read time-outs 0.5 s; idle connections checked every 30 s |
| Answers | `decode_responses=True`: strings, not bytes |
| Callers' own limits | the link cache `REDIS_TIMEOUT_MS` (100); the limiter `RATE_LIMIT_TIMEOUT_MS` (100) |

The pool waits instead of failing at once because, with the library's default of 100 connections, the load test
ran out at 1,000 users and tens of thousands of lookups fell back to Postgres.

## Every key

| Key | Type | Lives | Written by | Holds |
|---|---|---|---|---|
| `link:<code>` | string | 300 s; an unknown code 60 s | the redirect, after a miss (`FILL`) | JSON `{"id", "company", "to", "trash"}`, or `none` for an unknown code |
| `link-gen:<code>` | counter | 3,600 s from the last change | `forget()`, after every committed change to the link | how many times the link has changed |
| `rl:<rule>:<value>:<block>` | counter | two windows + 60 s: 180 s for a minute rule, 1,860 s for a 15-minute rule | the limiter | requests from that key in that block |
| `worker:heartbeat` | string | 15 s; rewritten every 5 s | the worker | the Unix time; there means "the worker runs" |
| `snip:health:latest` | string | no expiry; replaced each sample | the worker's System health job | the newest sample of every queue, JSON |
| `snip:health:samples` | list | no expiry; trimmed to `HEALTH_HISTORY_MINUTES` (60), 360 samples | the same | short samples, newest first, for the chart and "growing" |
| `snip:health:sampler` | string | 0.9 × `HEALTH_SAMPLE_SECONDS`: 9 s | the same, `SET NX` | a lock: some worker sampled just now |
| `snip:health:active` | hash | no expiry; rewritten each sample | the same | each warning that's on → since when |
| `snip:health:told:<kind>:<queue>` | string | `HEALTH_QUIET_MINUTES` (60), renewed while the warning lasts | the same | this warning was already told to the admins |

`<code>` is always lowercase. A told key looks like `snip:health:told:dead_letters:email.send` or
`snip:health:told:growing:clicks`.

## The link cache

Used only with `REDIRECT_MODE=redis` (the default). With `postgres`, every redirect asks Postgres.

1. **A redirect** reads `link:<code>` and `link-gen:<code>` in one `MGET`. Cached → done: no Postgres at all.
2. **A miss** asks Postgres (`snip_link_by_code()`), then saves the answer with the `FILL` Lua script, but only if
   `link-gen:<code>` is still what it was before Postgres was asked.
3. **Every change to a link** (create, edit, Trash, restore, erase) calls `forget(code)` after its commit: the
   counter goes up by 1, then the answer is deleted, in one transaction (`MULTI`).

Step 2's check is what keeps AC8 ("after an edit, the very next request gets the new destination"): without it, a
lookup that read the old destination just before an edit could save it just after the edit's delete, and serve
it for 5 minutes. Creating a link also forgets it, which drops a cached "no such code".

`forget()` is called in both modes, so switching back to `redis` never serves an old answer. "Test the redirect"
(`find_explained`) only reads the cache, never fills it.

## Rate limits

`RATE_LIMIT_BACKEND=redis` (the default) keeps the counters here; `postgres` keeps the same counters in the
`rate_limits` table. The rules are the same either way (`services/rate_limit.py`):

| Rule | Key value | Limit | If the counters can't be read | Checked by |
|---|---|---|---|---|
| `email` | the work email, lowercase | 5 per 15 min | refuse: 503 `RATE_LIMIT_UNAVAILABLE` | sign-in, code requests, sign-up, Forgot password (`limit_auth`) |
| `auth-ip` | the client IP | 20 per 15 min | refuse | the same, together with `email` |
| `user` | the user id | 120 per min | let through | every signed-in request (`middleware/auth.py`) |
| `ip` | the client IP | 300 per min | let through | the redirect |
| `code` | the short code, lowercase | 5,000 per min | let through | the redirect, only for a well-formed code |
| `redirect-test` | the user id | 10 per min | refuse | "Test the redirect" (`routes/links/link_qr.py`): it makes Snip fetch a site someone typed |

How a check works:

- `<block>` is the Unix time the window started: `now // window * window`. `<rule>:<value>` is cut at 200
  characters.
- One pipeline per request, however many rules: `INCR` this block, `EXPIRE … NX` once, `GET` the previous block.
- **Sliding window:** the estimate is this block's count plus the share of the previous block's count that falls
  in the last window (a quarter into the block: this block + previous × 3/4). A plain fixed window let 600
  requests through in 4 seconds against a 300-a-minute limit in the load test.
- Every request is counted, even a refused one, so someone who keeps going stays refused.
- A request let through unchecked is counted in `limit_checks_skipped` on `/health` and logged at most once a
  second.

The client IP is the socket's address unless that is one of `TRUSTED_PROXIES` (`client_ip`): see
[`config.md`](config.md).

The `email` and `ip` keys hold people's email addresses and IP addresses in their names. Never copy key names out
of Redis into logs, notes or docs.

## When Redis is down or slow

| What | Then |
|---|---|
| A redirect | asks Postgres instead (logged); the click is still recorded |
| `forget()` after a change | logged; the old answer can be served for up to 300 s, until its key expires |
| A limit that lets through | the request goes on unchecked (counted) |
| A limit that refuses | 503 `RATE_LIMIT_UNAVAILABLE`: no sign-in without a guard |
| `/health` | 503 `REDIS_NOT_ACTIVE` |
| The worker's heartbeat | `/health` and System health say the worker isn't running |
| System health | the worker's sampling fails and tries again next time. The page reads its samples from Redis, so it answers 500 until Redis is back (Redis's errors aren't the ones `middleware/errors.py` turns into 503) |

## Looking at it yourself

Look by key family, never by printing whole keys or values:

```bash
.venv/bin/python - <<'EOF'
import asyncio
from collections import Counter
from redis.asyncio import Redis
import config

async def main():
    r = Redis.from_url(config.REDIS_URL, decode_responses=True)
    families = Counter()
    async for key in r.scan_iter(count=500):  # SCAN, never KEYS: it doesn't block Redis
        first, _, rest = key.partition(":")
        # "rl:ip", "snip:health", "link", "link-gen", "worker": never the email, IP or code after them
        families[f"{first}:{rest.split(':')[0]}" if first in ("rl", "snip") else first] += 1
    for family, n in sorted(families.items()):
        print(f"{family:<24} {n}")
    await r.aclose()
asyncio.run(main())
EOF
```

Emptying development's database 0 is safe but not free: limit counters start again, the cache refills from
Postgres, the heartbeat comes back within 5 s, the System health chart loses its hour, and a warning that's still
on is told to the admins again. Never empty database 14 or 15 while a drill or the tests run.

## Changing it

- **A new key:** give it a prefix of its own, an expiry (or a reason it needs none, written next to it), and a
  fallback for when Redis fails. Add it to the table above.
- **New things to cache:** only answers Postgres can rebuild, with a way to forget them after a change, like
  `link-gen`.
- **Changing a limit:** edit the `Rule` in `services/rate_limit.py` and the table above; the tests in
  `tests/test_rate_limits.py` check the limits and what happens when the counters fail.

## Tests

| File | What it proves |
|---|---|
| `tests/links/test_redirects.py` | served from the cache; the very next request after an edit (AC8); a slow lookup can't put an old destination back; Redis down → Postgres; the redirect limits |
| `tests/test_rate_limits.py` | every rule; the sliding window (a burst at :59 still counts at :00); refused tries counted; sign-in fails closed, the rest open; the pool's size and wait |
| `tests/admin/test_health.py` | the heartbeat; 503 when Redis is down; the tests use their own Redis database |
| `tests/admin/test_system_health.py` | samples, the lock, the hour kept, warnings told once |
