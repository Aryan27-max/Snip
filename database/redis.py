"""The connection to Redis.

Redis is Snip's fast, in-memory layer in front of Postgres. Postgres stays the source of truth;
Redis only holds things that are small, hot and fine to rebuild:
  - rate-limit counters        (Phase 5)
  - the code → destination cache for short links   (Phase 9)
  (clicks used to wait in a Redis Stream here; since Phase 16 they go through Kafka: services/links/clicks.py)
  - the worker's heartbeat     (now: shows on /health whether `python -m worker` is running)

Use it with:   r = redis()   then   await r.get("key")
"""

import asyncio
import weakref

from redis.asyncio import BlockingConnectionPool, Redis
from redis.exceptions import RedisError

import config

# The worker writes this key every few seconds with a short expiry. If the key is there, the worker is alive.
HEARTBEAT_KEY = "worker:heartbeat"
HEARTBEAT_SECONDS = 5

# One client per event loop. The API server has a single loop, so in practice that's one client (with its
# own pool of connections). Tests start a new loop for each request, and a Redis connection can't move
# between loops, so each loop gets its own client; it's dropped when its loop goes away.
_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Redis]" = weakref.WeakKeyDictionary()


def redis() -> Redis:
    """The Redis client for the running event loop.

    Timeouts are short on purpose: a slow Redis must never hold a request up. Every caller decides what a
    Redis failure means for it (Phase 5: redirects carry on, sign-ins are refused).

    The pool: up to REDIS_MAX_CONNECTIONS (500) connections per API process. When all are busy, a request
    WAITS for a free one, up to REDIS_POOL_WAIT_MS (100 ms), instead of failing at once. With the library's
    default (100 connections, no waiting) the load test ran out at 1,000 users: 38,413 link lookups and 9,947
    clicks fell back to Postgres, and some limit checks were skipped."""
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        pool = BlockingConnectionPool.from_url(
            config.REDIS_URL,
            max_connections=config.REDIS_MAX_CONNECTIONS,
            timeout=config.REDIS_POOL_WAIT_MS / 1000,  # then MaxConnectionsError, which callers handle
            decode_responses=True,  # give us str, not bytes
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            health_check_interval=30,  # re-check idle connections before using them
        )
        client = Redis.from_pool(pool)  # the client owns its pool and closes it with itself
        _clients[loop] = client
    return client


async def redis_ok() -> bool:
    """True if Redis answers PING. Never raises."""
    try:
        return bool(await redis().ping())
    except (RedisError, OSError):
        return False


async def close_redis() -> None:
    """Closes this loop's client (called when the API server or the worker shuts down)."""
    client = _clients.pop(asyncio.get_running_loop(), None)
    if client is not None:
        await client.aclose()
