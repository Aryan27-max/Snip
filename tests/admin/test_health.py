"""Phase 0: /health reports Postgres, Redis and the background worker (Phase 15: and both message brokers)."""

import asyncio

import config
import main
import worker
from services import rate_limit
from database.redis import HEARTBEAT_KEY, close_redis, redis
from helpers import api, skip_old_clicks


def test_health_reports_database_and_redis(monkeypatch):
    monkeypatch.setattr(rate_limit, "COUNTS", {"skipped": 0, "refused": 0})  # other tests make some fail
    skip_old_clicks()  # clicks other tests left on the Kafka test topic don't count here
    response = api().get("/health")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"  # main.py: no API answer is kept unless its route says so
    assert response.json() == {"status": "ok", "database": "active", "redis": "active", "worker": "not running",
                               "rabbitmq": "active", "kafka": "active",
                               "rate_limits": config.RATE_LIMIT_BACKEND, "row_level_security": "on (as snip_app)",
                               "redirects": config.REDIRECT_MODE, "click_queue": 0, "click_buffer": 0, "clicks_lost": 0,
                               "outbox_waiting": 0, "limit_checks_skipped": 0, "limit_checks_refused": 0}


def test_health_sees_the_worker_once_it_beats():
    async def one_beat():
        await worker.heartbeat()
        ttl = await redis().ttl(HEARTBEAT_KEY)
        await close_redis()
        return ttl

    ttl = asyncio.run(one_beat())
    assert 0 < ttl <= 15  # the key expires by itself if the worker stops
    assert api().get("/health").json()["worker"] == "running"


def test_health_is_503_when_redis_is_down(monkeypatch):
    async def down():
        return False

    monkeypatch.setattr(main, "redis_ok", down)
    response = api().get("/health")
    assert response.status_code == 503
    assert response.json()["error"] == "REDIS_NOT_ACTIVE"


def test_tests_use_their_own_redis_database():
    async def which_db():
        info = redis().connection_pool.connection_kwargs["db"]
        await close_redis()
        return info

    assert asyncio.run(which_db()) == 15


def test_health_reports_a_broker_that_is_down_without_failing(monkeypatch):
    """The API keeps serving without RabbitMQ or Kafka (redirects must answer); /health says what's missing."""
    from services.messaging import brokers

    async def down():
        return False

    monkeypatch.setattr(brokers, "rabbit_ok", down)
    monkeypatch.setattr(brokers, "kafka_ok", down)
    response = api().get("/health")
    assert response.status_code == 200
    assert (response.json()["rabbitmq"], response.json()["kafka"]) == ("not reachable", "not reachable")
