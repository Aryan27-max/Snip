"""Phase 5: rate limits (PRD v1.1 section 11). Every test here runs twice: counters in Redis, then in Postgres."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import config
import services.rate_limit as rate_limit
from helpers import api, as_user, one, sql
from services.cleanup import remove_expired
from services.rate_limit import AUTH_EMAIL, REDIRECT_IP, USER, check, ip_key

STRANGER = "nobody@sniptest.in"  # no account: limited all the same, so a 429 reveals nothing


@pytest.fixture(params=["redis", "postgres"], autouse=True)
def backend(request, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_BACKEND", request.param)
    return request.param


@pytest.fixture(autouse=True)
def steady_clock(monkeypatch):
    """The limiter's clock stands still at the start of a window (1,800,000,000 s is a whole minute and a whole
    15 minutes), so a window can't end in the middle of a test and reset the counts."""
    monkeypatch.setattr(rate_limit, "_now", lambda: 1_800_000_000.0)


@pytest.fixture(autouse=True)
def no_email(monkeypatch):
    """Code and reset emails go nowhere (the routes would answer 503 when SMTP is down)."""
    import routes.auth.auth
    import routes.auth.password

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(routes.auth.auth, "send_otp_email", nothing)
    monkeypatch.setattr(routes.auth.password, "send_otp_email", nothing)


def sign_in(email: str, headers: dict | None = None):
    return api().post("/auth/login", json={"email": email, "password": "Wrong-Ladder-42"}, headers=headers or {})


# ---------- Sign-in: 5 per 15 minutes per email ----------


def test_the_sixth_try_for_one_email_gets_429_with_retry_after(backend):
    for n in range(5):
        response = sign_in(STRANGER)
        assert response.status_code == 401
        assert response.headers["RateLimit-Limit"] == "5"
        assert response.headers["RateLimit-Remaining"] == str(4 - n)

    sixth = sign_in(STRANGER)
    assert (sixth.status_code, sixth.json()["error"]) == (429, "TOO_MANY_REQUESTS")
    # Sliding window: all 6 tries (the refused one counts too, AC10) are in this 15-minute block. A try fits
    # again once 1 + 6 × (share of the block still inside the last 15 minutes) ≤ 5, i.e. 5 minutes into the
    # next block: 15 + 5 = 20 minutes from now (the clock stands at the start of a block).
    assert int(sixth.headers["Retry-After"]) == 20 * 60
    assert sixth.headers["RateLimit-Remaining"] == "0"
    assert "Too many attempts" in sixth.json()["message"]

    assert sign_in("dev@sniptest.in").status_code == 401  # another email is still fine


def test_the_right_password_is_also_refused_once_over_the_limit(backend):
    for _ in range(5):
        sign_in("dev@sniptest.in")
    from helpers import PASSWORD, set_password

    set_password(3)
    right = api().post("/auth/login", json={"email": "dev@sniptest.in", "password": PASSWORD})
    assert right.status_code == 429  # no guessing "is this the one?" past the limit


def test_sign_in_codes_and_forgot_password_share_the_email_count(backend):
    email = "dev@sniptest.in"
    api().post("/auth/login", json={"email": email, "password": "x"})
    api().post("/auth/code", json={"email": email})
    api().post("/auth/forgot-password", json={"email": email})
    api().post("/auth/code", json={"email": email.upper()})  # the same email, however it's typed
    api().post("/auth/forgot-password", json={"email": email})
    assert api().post("/auth/code", json={"email": email}).status_code == 429


def test_every_try_is_counted_even_refused_ones(backend):
    for _ in range(7):
        sign_in(STRANGER)
    if backend == "postgres":
        assert one("SELECT hits FROM rate_limits WHERE key = :k", k=f"email:{STRANGER}") == 7
    else:
        from conftest import _test_redis

        keys = _test_redis().keys(f"rl:email:{STRANGER}:*")
        assert len(keys) == 1 and int(_test_redis().get(keys[0])) == 7
        # Redis forgets it by itself, after two blocks: it's still read as the previous block in the next one.
        assert 15 * 60 < _test_redis().ttl(keys[0]) <= 2 * 15 * 60 + 60


def test_tries_still_count_in_the_next_block_until_they_slide_out(backend, monkeypatch):
    start = rate_limit._now()
    for _ in range(6):
        sign_in(STRANGER)
    assert sign_in(STRANGER).status_code == 429
    # A new 15-minute block starts: a fixed window would forget the 7 tries here. The sliding window still
    # sees nearly all of them (they're within the last 15 minutes), so it's still refused.
    monkeypatch.setattr(rate_limit, "_now", lambda: start + 15 * 60)
    assert sign_in(STRANGER).status_code == 429
    # Two blocks later the old tries have slid out: back to normal (401: wrong password, not 429).
    monkeypatch.setattr(rate_limit, "_now", lambda: start + 30 * 60)
    assert sign_in(STRANGER).status_code == 401


# ---------- Sign-in: 20 per 15 minutes per IP ----------


def test_one_address_can_try_only_20_emails(backend):
    for n in range(20):
        assert sign_in(f"guess{n}@sniptest.in").status_code == 401
    assert sign_in("guess20@sniptest.in").status_code == 429


def test_x_forwarded_for_is_believed_only_from_our_own_proxy(backend, monkeypatch):
    for n in range(20):  # each "says" it's a different address, but it isn't from our proxy
        sign_in(f"guess{n}@sniptest.in", {"X-Forwarded-For": f"198.51.100.{n}"})
    assert sign_in("guess20@sniptest.in", {"X-Forwarded-For": "198.51.100.99"}).status_code == 429

    # Now the test client counts as our proxy (like the Next.js frontend): the forwarded address is the visitor.
    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"testclient"})
    assert sign_in("guess21@sniptest.in", {"X-Forwarded-For": "203.0.113.9"}).status_code == 401
    # The rightmost address our proxy added wins; what the visitor wrote further left doesn't.
    for n in range(19):
        sign_in(f"other{n}@sniptest.in", {"X-Forwarded-For": f"10.0.0.{n}, 203.0.113.9"})
    assert sign_in("last@sniptest.in", {"X-Forwarded-For": "10.9.9.9, 203.0.113.9"}).status_code == 429


@pytest.mark.parametrize("address, key", [
    ("49.36.10.7", "49.36.10.7"),
    ("2401:4900:1c3a:9f2e:1234:5678:9abc:def0", "2401:4900:1c3a:9f2e::/64"),  # a phone's whole /64
    ("2401:4900:1c3a:9f2e::1", "2401:4900:1c3a:9f2e::/64"),
    ("::ffff:49.36.10.7", "49.36.10.7"),
    ("not-an-ip", "not-an-ip"),
    ("", "unknown"),
])
def test_ip_keys(address, key):
    assert ip_key(address) == key


# ---------- Signed in: 120 per minute per user ----------


def test_a_signed_in_user_gets_120_requests_a_minute(backend):
    headers = as_user(3)
    client = api()
    for _ in range(120):
        assert client.get("/auth/me", headers=headers).status_code == 200
    over = client.get("/auth/me", headers=headers)
    # 121 counted this block: one more fits once 1 + 121 × (share still inside the last minute) ≤ 120,
    # a second into the next minute.
    assert over.status_code == 429 and int(over.headers["Retry-After"]) == 61
    assert api().get("/auth/me", headers=as_user(1)).status_code == 200  # someone else is fine


# ---------- When the counter store fails (PRD FR-RL4) ----------


def broken(monkeypatch, backend, how):
    name = "_count_in_redis" if backend == "redis" else "_count_in_postgres"
    monkeypatch.setattr(rate_limit, name, how)


async def _raises(*args):
    raise ConnectionError("store is down")


async def _slow(*args):
    await asyncio.sleep(1)
    return 1


@pytest.mark.parametrize("how", [_raises, _slow], ids=["down", "too slow"])
def test_sign_in_fails_closed(backend, monkeypatch, how):
    monkeypatch.setattr(config, "RATE_LIMIT_TIMEOUT_MS", 100)
    broken(monkeypatch, backend, how)
    response = sign_in("dev@sniptest.in")
    assert (response.status_code, response.json()["error"]) == (503, "RATE_LIMIT_UNAVAILABLE")


@pytest.mark.parametrize("how", [_raises, _slow], ids=["down", "too slow"])
def test_signed_in_requests_and_redirects_fail_open(backend, monkeypatch, how):
    monkeypatch.setattr(config, "RATE_LIMIT_TIMEOUT_MS", 100)
    broken(monkeypatch, backend, how)
    me = api().get("/auth/me", headers=as_user(3))
    assert me.status_code == 200 and "RateLimit-Limit" not in me.headers  # nothing was counted, so no promise
    decision = asyncio.run(check(REDIRECT_IP, "49.36.10.7"))
    assert decision.allowed and not decision.checked


# ---------- The redirect rule (used by the public redirect in Phase 9) ----------


def test_the_301st_redirect_from_one_ip_in_a_minute_is_refused(backend):
    async def three_hundred_and_one():
        return [await check(REDIRECT_IP, "49.36.10.7") for _ in range(301)]

    decisions = asyncio.run(three_hundred_and_one())
    assert all(d.allowed for d in decisions[:300]) and not decisions[300].allowed
    assert decisions[300].reset_after == 61  # 301 this minute: a request fits again 1 s into the next one
    assert asyncio.run(check(REDIRECT_IP, "49.36.10.8")).allowed  # another IP still gets through
    if backend == "postgres":  # AC10: the counter row shows 301
        assert one("SELECT hits FROM rate_limits WHERE key = 'ip:49.36.10.7'") == 301


# ---------- Clean-up (Postgres backend) ----------


def test_cleanup_deletes_windows_that_have_ended():
    now = datetime.now(timezone.utc)
    sql("INSERT INTO rate_limits(key, window_start, hits) VALUES ('ip:old', :old, 3), ('email:live', :live, 2)",
        old=now - timedelta(minutes=31), live=now - timedelta(minutes=16))  # two 15-minute blocks are kept
    assert asyncio.run(remove_expired())["rate_limits"] == 1
    assert [r[0] for r in sql("SELECT key FROM rate_limits")] == ["email:live"]


def test_rules_match_the_prd():
    assert (AUTH_EMAIL.limit, AUTH_EMAIL.window, AUTH_EMAIL.fail_open) == (5, 900, False)
    assert (USER.limit, USER.window) == (120, 60)
    assert (REDIRECT_IP.limit, REDIRECT_IP.window, REDIRECT_IP.fail_open) == (300, 60, True)


# ---------- The sliding window (after the load test: a fixed window let 2× through at :00) ----------


def test_a_burst_at_59_is_still_counted_at_00(backend, monkeypatch):
    """The load test's run 5: 300 redirects at :59, then more at :00. A fixed window allowed 600 in a few
    seconds; the sliding one sees the :59 burst in the last minute and lets only a few more through."""
    start = 1_800_000_000.0  # the start of a minute
    monkeypatch.setattr(rate_limit, "_now", lambda: start + 59)

    async def burst(n):
        return [await check(REDIRECT_IP, "49.36.10.7") for _ in range(n)]

    assert all(d.allowed for d in asyncio.run(burst(300)))
    assert not asyncio.run(burst(1))[0].allowed  # the 301st at :59

    # 1 s into the next minute: the last minute still holds 59/60 of the 301 counted = 295.98 → 295 (rounded
    # down). So 5 more fit (295 + 5 = 300), then it's 429 again. A fixed window would have allowed 300 here.
    monkeypatch.setattr(rate_limit, "_now", lambda: start + 61)
    after = asyncio.run(burst(10))
    assert [d.allowed for d in after] == [True] * 5 + [False] * 5


def test_retry_after_is_true(backend, monkeypatch):
    """Coming back after exactly Retry-After seconds works; a second earlier doesn't."""
    start = 1_800_000_000.0 + 30  # half way through a minute

    async def burst(n):
        return [await check(REDIRECT_IP, "49.36.10.9") for _ in range(n)]

    monkeypatch.setattr(rate_limit, "_now", lambda: start)
    refused = asyncio.run(burst(301))[-1]
    assert not refused.allowed
    wait = refused.reset_after
    monkeypatch.setattr(rate_limit, "_now", lambda: start + wait - 1)
    assert not asyncio.run(burst(1))[0].allowed  # (this one is counted too, as every request is)
    monkeypatch.setattr(rate_limit, "_now", lambda: start + wait + 1)  # +1: the early try above counted
    assert asyncio.run(burst(1))[0].allowed


def test_the_counts_shown_are_the_last_minute(backend, monkeypatch):
    """A check's hits (and so RateLimit-Remaining) and peek ("Test the redirect") use the same estimate."""
    start = 1_800_000_000.0
    monkeypatch.setattr(rate_limit, "_now", lambda: start + 10)

    async def go():
        for _ in range(120):
            await check(REDIRECT_IP, "49.36.10.10")

    asyncio.run(go())
    monkeypatch.setattr(rate_limit, "_now", lambda: start + 75)  # a quarter of the way into the next minute
    assert asyncio.run(rate_limit.peek(REDIRECT_IP, "49.36.10.10")) == 90  # 120 × 3/4
    decision = asyncio.run(check(REDIRECT_IP, "49.36.10.10"))
    assert (decision.hits, decision.remaining) == (91, 209)


# ---------- Skipped checks are counted and shown (after the load test: 41–71% skipped, unseen) ----------


def test_skipped_and_refused_checks_show_on_health(backend, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_TIMEOUT_MS", 100)
    monkeypatch.setattr(rate_limit, "COUNTS", {"skipped": 0, "refused": 0})
    broken(monkeypatch, backend, _raises)
    for _ in range(3):
        asyncio.run(check(REDIRECT_IP, "49.36.10.7"))  # let through unchecked
    assert sign_in(STRANGER).status_code == 503  # refused
    health = api().get("/health").json()
    assert (health["limit_checks_skipped"], health["limit_checks_refused"]) == (3, 1)


def test_failures_are_logged_once_a_second_with_a_count(backend, monkeypatch, caplog):
    """Under load every redirect's check can fail: one warning each (87,000 a minute in the load test) cost
    CPU when there was none to spare. Now: one line a second per process, saying how many."""
    monkeypatch.setattr(config, "RATE_LIMIT_TIMEOUT_MS", 100)
    monkeypatch.setattr(rate_limit, "COUNTS", {"skipped": 0, "refused": 0})
    # Each test's asyncio.run is a new event loop; earlier tests can leave counts waiting for a loop that ended.
    monkeypatch.setattr(rate_limit, "_unchecked", {"skipped": 0, "refused": 0, "names": "", "error": None, "flush": None})
    broken(monkeypatch, backend, _raises)

    async def many():
        for _ in range(50):
            await check(REDIRECT_IP, "49.36.10.7")
        await asyncio.sleep(1.2)  # the summary is written a second after the first failure

    with caplog.at_level("WARNING", logger="snip.services.rate_limit"):
        asyncio.run(many())
    lines = [r.getMessage() for r in caplog.records if "couldn't be checked" in r.getMessage()]
    assert len(lines) == 1 and "50 let through unchecked" in lines[0] and "since start 50 let through" in lines[0]


# ---------- The Redis pool (after the load test: 100 connections ran out at 1,000 users) ----------


def test_the_redis_pool_is_large_and_waits_for_a_free_connection(backend):
    from redis.asyncio import BlockingConnectionPool

    from database.redis import redis

    async def pool():
        return redis().connection_pool

    found = asyncio.run(pool())
    assert isinstance(found, BlockingConnectionPool)
    assert found.max_connections == config.REDIS_MAX_CONNECTIONS == 500
    assert found.timeout == config.REDIS_POOL_WAIT_MS / 1000 == 0.1
