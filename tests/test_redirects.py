"""Phase 9: the public redirect GET /<code> (PRD v1.1 section 9: FR-R1–R7, FR-RL1–RL4, AC8–AC11).

Tests that depend on REDIRECT_MODE take the `mode` fixture and run twice: once with Postgres only (Module 2:
lookup and click INSERT in the request) and once with Redis (cached lookups, clicks queued for the worker).
In redis mode, drain() does the worker's job, so the click counts can be checked.

The world below (on top of the seeded companies and people in helpers.py):
    Snip Test Co · workspace 1 "Diwali Campaign": Meera coordinator, Dev member
        1 diwali-mix  → Spotify playlist      (owner Meera)
        2 dw          → example.com/sale      (owner Meera)
        3 brass-lamps → example.com/lamps     (owner Dev)
    Other Co · workspace 2 "Other": Olga coordinator
        4 other-co    → other.example.com     (owner Olga)
"""

import asyncio

import pytest

import config
from database.redis import close_redis, redis
from database.tenant import SYSTEM
from helpers import api, as_app, one, signed_in, sql
from main import app
from routes.redirects import CODE_SHAPE
from services import clicks, rate_limit, redirects
from services.cleanup import remove_expired
from services.links import RESERVED

SPOTIFY = "https://open.spotify.com/playlist/37i9dQZF1DX0XUfTFmNBRM"
NEW_PLAYLIST = "https://open.spotify.com/playlist/0newDiwaliHits2026"

IPHONE_INSTAGRAM = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
                    "Mobile/15E148 Instagram 334.0.4.32.98")
ANDROID_CHROME = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Mobile Safari/537.36"
WINDOWS_CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
MAC_SAFARI = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"
CUBOT_PHONE = "Mozilla/5.0 (Linux; Android 11; Cubot X30) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"
WHATSAPP_PREVIEW = "WhatsApp/2.24.10.79 A"
FACEBOOK_PREVIEW = "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)"
SLACK_PREVIEW = "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)"


@pytest.fixture(params=["redis", "postgres"])
def mode(request, monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", request.param)
    return request.param


@pytest.fixture(autouse=True)
def world():
    sql("INSERT INTO workspaces(company_id, name, created_by) VALUES (1, 'Diwali Campaign', 2), (2, 'Other', 4)")
    sql("INSERT INTO workspace_members(workspace_id, user_id, company_id, role, added_by) VALUES "
        "(1, 2, 1, 'coordinator', 2), (1, 3, 1, 'member', 2), (2, 4, 2, 'coordinator', 4)")
    sql("INSERT INTO links(company_id, workspace_id, owner_id, code, destination) VALUES "
        "(1, 1, 2, 'diwali-mix', :spotify), (1, 1, 2, 'dw', 'https://example.com/sale'), "
        "(1, 1, 3, 'brass-lamps', 'https://example.com/lamps'), (2, 2, 4, 'other-co', 'https://other.example.com')",
        spotify=SPOTIFY)


@pytest.fixture(autouse=True)
def steady_clock(monkeypatch):
    """The limiter's clock stands at the start of a minute, so a window can't end in the middle of a test."""
    monkeypatch.setattr(rate_limit, "_now", lambda: 1_800_000_000.0)


def visit(path: str, browser=None, **headers):
    return (browser or api()).get(path, headers=headers, follow_redirects=False)


def drain() -> int:
    """The worker's job: move queued clicks into Postgres. Returns how many it saved."""
    async def run():
        try:
            return await clicks.save_queued()
        finally:
            await close_redis()

    return asyncio.run(run())


def in_redis(work):
    """Runs an async function that uses Redis, then closes this loop's client."""
    async def run():
        try:
            return await work()
        finally:
            await close_redis()

    return asyncio.run(run())


def saved_clicks(mode: str, where: str = "true") -> int:
    if mode == "redis":
        drain()
    return one(f"SELECT count(*) FROM clicks WHERE {where}")


# ---------- FR-R1, FR-R2, AC8: the right destination, with the right headers ----------


def test_a_short_link_answers_302_with_its_destination(mode):
    response = visit("/diwali-mix")
    assert response.status_code == 302
    assert response.headers["location"] == SPOTIFY
    assert response.headers["cache-control"] == "private, max-age=90"  # never a 301, never cached for long


def test_after_an_edit_the_very_next_request_gets_the_new_destination(mode):
    assert visit("/diwali-mix").headers["location"] == SPOTIFY  # in redis mode, it's cached now
    assert signed_in("meera@sniptest.in").patch("/links/1", json={"destination": NEW_PLAYLIST}).status_code == 200
    assert visit("/diwali-mix").headers["location"] == NEW_PLAYLIST  # AC8


def test_codes_match_whatever_the_case(mode):
    assert visit("/DIWALI-Mix").headers["location"] == SPOTIFY
    assert visit("/DW").headers["location"] == "https://example.com/sale"


def test_a_code_made_after_someone_tried_it_works_at_once(mode):
    assert visit("/fresh-code").status_code == 404  # in redis mode, "no such code" is now cached
    body = {"workspace_id": 1, "destination": "https://example.com/fresh", "alias": "fresh-code"}
    assert signed_in("meera@sniptest.in").post("/links", json=body).status_code == 201
    assert visit("/fresh-code").headers["location"] == "https://example.com/fresh"


# ---------- FR-R3, AC11: unknown, in Trash, restored, erased ----------


def test_an_unknown_code_gets_a_404_page_that_is_never_cached(mode):
    response = visit("/diwali-mx")
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert "This link doesn" in response.text and "localhost:8000/diwali-mx" in response.text


def test_a_link_in_trash_is_410_until_restored_and_after_30_days_it_is_gone(mode):
    meera = signed_in("meera@sniptest.in")
    assert visit("/diwali-mix").status_code == 302
    assert meera.delete("/links/1").status_code == 200
    gone = visit("/diwali-mix")
    assert gone.status_code == 410 and "turned off" in gone.text and gone.headers["cache-control"] == "no-store"
    assert meera.post("/links/1/restore").status_code == 200
    assert visit("/diwali-mix").headers["location"] == SPOTIFY  # AC11: redirects again

    assert meera.delete("/links/1").status_code == 200
    sql("UPDATE links SET deleted_at = now() - interval '31 days' WHERE id = 1")
    assert in_redis(remove_expired)["erased_links"] == 1  # the clean-up job erases it …
    assert visit("/diwali-mix").status_code == 404  # … and the cache forgets it: gone


def test_odd_paths_get_the_404_page_without_a_lookup_and_nothing_is_echoed_raw(mode, monkeypatch):
    async def no_lookup(code):
        raise AssertionError("a path that can't be a code must not be looked up")

    monkeypatch.setattr(redirects, "find", no_lookup)
    for path in ["/wp-login.php", "/favicon.ico", "/-dw", "/a" * 50]:
        assert visit(path).status_code == 404, path
    attack = visit("/<img src=x onerror=alert(1)>")
    assert attack.status_code == 404
    assert "<img" not in attack.text and "&lt;img src=x onerror=alert(1)&gt;" in attack.text
    assert attack.headers["content-security-policy"].startswith("default-src 'none'")  # and no scripts at all
    assert attack.headers["x-content-type-options"] == "nosniff"


# ---------- FR-R5, AC9: every 302 has exactly one click row ----------


def test_every_302_has_exactly_one_click_row(mode):
    for _ in range(20):
        assert visit("/diwali-mix").status_code == 302
    if mode == "redis":
        assert one("SELECT count(*) FROM clicks") == 0  # queued, not saved yet …
        assert drain() == 20  # … until the worker runs
        assert drain() == 0
    assert one("SELECT count(*) FROM clicks WHERE link_id = 1 AND NOT is_bot") == 20


def test_a_click_holds_where_from_and_what_device_and_never_the_ip(mode):
    visit("/diwali-mix", **{"User-Agent": IPHONE_INSTAGRAM, "Referer": "https://l.instagram.com/?u=x"})
    visit("/diwali-mix", **{"User-Agent": ANDROID_CHROME, "Referer": "https://www.google.co.in/"})
    visit("/diwali-mix", **{"User-Agent": WINDOWS_CHROME})
    visit("/diwali-mix", **{"User-Agent": MAC_SAFARI, "Referer": "https://news.ycombinator.com/item?id=1"})
    if mode == "redis":  # the queue holds the hash too, never the address
        entries = in_redis(lambda: redis().xrange(clicks.QUEUE))
        assert all("testclient" not in str(fields) for _, fields in entries)
    assert saved_clicks(mode) == 4
    rows = sql("SELECT referrer, device, ip_hash, is_bot, country FROM clicks ORDER BY id")
    assert [(r.referrer, r.device) for r in rows] == [
        ("instagram", "iOS"), ("google", "Android"), ("direct", "Windows"), ("news.ycombinator.com", "macOS")]
    assert {r.ip_hash for r in rows} == {clicks.ip_hash("testclient")}  # same visitor, same hash: uniques can be counted
    assert all(len(r.ip_hash) == 32 and not r.is_bot and r.country is None for r in rows)


def test_bots_and_head_requests_get_the_302_but_are_not_counted(mode):
    head = api().head("/diwali-mix", follow_redirects=False)
    assert head.status_code == 302 and head.headers["location"] == SPOTIFY
    for agent in [WHATSAPP_PREVIEW, FACEBOOK_PREVIEW, SLACK_PREVIEW]:
        assert visit("/diwali-mix", **{"User-Agent": agent}).headers["location"] == SPOTIFY
    visit("/diwali-mix", **{"User-Agent": ANDROID_CHROME})
    assert saved_clicks(mode) == 4  # three bots (marked) and one person; HEAD saves nothing
    assert one("SELECT count(*) FROM clicks WHERE NOT is_bot") == 1


def test_a_click_that_cant_be_saved_still_redirects_and_is_counted_as_lost(mode, monkeypatch):
    async def broken(visit):
        raise ConnectionError("postgres said no")

    monkeypatch.setattr(clicks, "save_now", broken)
    monkeypatch.setattr(clicks, "queue", broken)  # redis mode: the queue is down too, so it tries Postgres
    monkeypatch.setitem(clicks.COUNTS, "lost", 0)
    response = visit("/diwali-mix")
    assert response.status_code == 302 and response.headers["location"] == SPOTIFY  # FR-R6
    assert api().get("/health").json()["clicks_lost"] == 1


# ---------- Redis mode: the cache and the queue ----------


def test_a_cached_link_is_served_from_redis(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    assert visit("/diwali-mix").status_code == 302
    cached, ttl = in_redis(lambda: asyncio.gather(redis().get("link:diwali-mix"), redis().ttl("link:diwali-mix")))
    assert SPOTIFY in cached and 0 < ttl <= redirects.LIVE_SECONDS

    async def no_postgres(code):
        raise AssertionError("a cached link must not ask Postgres")

    monkeypatch.setattr(redirects, "_from_postgres", no_postgres)
    assert visit("/diwali-mix").headers["location"] == SPOTIFY


def test_a_slow_lookup_cant_put_an_old_destination_back_after_an_edit(monkeypatch):
    """The race forget() and FILL prevent: a lookup reads the old destination, an edit commits and clears
    the cache, then the slow lookup tries to cache what it read. It must not."""
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    old = redirects._encode(redirects.Target(1, 1, SPOTIFY, False))

    async def race():
        r = redis()
        generation = await r.get("link-gen:diwali-mix")  # 1. a lookup misses and notes the counter …
        await redirects.forget("diwali-mix")  # 2. … an edit is committed and clears the code …
        filled = await r.eval(redirects.FILL, 2, "link:diwali-mix", "link-gen:diwali-mix", generation or "", old, 300)
        return filled, await r.get("link:diwali-mix")  # 3. … and the slow lookup tries to save what it read

    assert in_redis(race) == (None, None)  # refused: nothing cached


@pytest.mark.parametrize("trouble", ["down", "slow"])
def test_when_redis_fails_the_redirect_uses_postgres(monkeypatch, trouble):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    monkeypatch.setattr(config, "REDIS_TIMEOUT_MS", 100)

    class Broken:
        def __getattr__(self, name):
            async def fail(*args, **kwargs):
                if trouble == "slow":
                    await asyncio.sleep(2)
                raise ConnectionError("redis is down")

            return fail

    monkeypatch.setattr(redirects, "redis", lambda: Broken())
    monkeypatch.setattr(clicks, "redis", lambda: Broken())
    response = visit("/diwali-mix")
    assert response.status_code == 302 and response.headers["location"] == SPOTIFY
    assert one("SELECT count(*) FROM clicks") == 1  # saved straight to Postgres instead


def test_postgres_mode_uses_no_redis_for_the_lookup_or_the_click(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "postgres")

    def no_redis():
        raise AssertionError("postgres mode must not touch Redis here")

    monkeypatch.setattr(redirects, "redis", no_redis)
    monkeypatch.setattr(clicks, "redis", no_redis)
    assert visit("/diwali-mix").headers["location"] == SPOTIFY
    assert one("SELECT count(*) FROM clicks") == 1


def test_a_click_is_saved_once_even_if_the_worker_saves_it_twice(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    for _ in range(5):
        visit("/diwali-mix")

    async def save_the_same_batch_twice():
        r = redis()
        await clicks._ensure_group(r)
        entries = (await r.xreadgroup(clicks.GROUP, "worker-a", {clicks.QUEUE: ">"}, count=100))[0][1]
        return await clicks._save_batch(r, entries), await clicks._save_batch(r, entries)  # a retry after a crash

    assert in_redis(save_the_same_batch_twice) == (5, 0)
    assert one("SELECT count(*) FROM clicks") == 5


def test_clicks_a_stopped_worker_left_unfinished_are_taken_over(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    monkeypatch.setattr(clicks, "STUCK_MS", 0)  # don't wait the usual 30 seconds
    for _ in range(3):
        visit("/diwali-mix")

    async def read_and_die():  # a worker reads the clicks, then stops before saving them
        r = redis()
        await clicks._ensure_group(r)
        await r.xreadgroup(clicks.GROUP, "worker-that-died", {clicks.QUEUE: ">"}, count=100)

    in_redis(read_and_die)
    assert drain() == 3  # another worker takes them over
    assert one("SELECT count(*) FROM clicks") == 3
    assert in_redis(clicks.waiting) == 0


def test_one_click_postgres_refuses_is_dropped_and_the_rest_are_saved(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    visit("/dw", **{"Referer": "https://good.example/"})
    visit("/dw", **{"Referer": "https://poison.example/"})
    visit("/dw", **{"Referer": "https://fine.example/"})
    sql("ALTER TABLE clicks ADD CONSTRAINT test_poison CHECK (referrer <> 'poison.example')")  # as if a bug
    try:
        assert drain() == 2  # the batch failed, so they were saved one by one, without the refused one
    finally:
        sql("ALTER TABLE clicks DROP CONSTRAINT test_poison")
    assert [r[0] for r in sql("SELECT referrer FROM clicks ORDER BY id")] == ["good.example", "fine.example"]
    assert in_redis(clicks.waiting) == 0  # nothing stuck behind it


def test_health_shows_the_clicks_waiting_in_the_queue(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    for _ in range(3):
        visit("/dw")
    health = api().get("/health").json()
    assert (health["redirects"], health["click_queue"]) == ("redis", 3)
    drain()
    assert api().get("/health").json()["click_queue"] == 0


def test_a_click_for_a_link_erased_since_it_was_queued_is_dropped(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    visit("/brass-lamps")
    sql("DELETE FROM links WHERE id = 3")
    assert drain() == 0  # nothing to attach it to; the rest of the batch isn't held up
    assert in_redis(clicks.waiting) == 0


# ---------- FR-RL1–RL4, AC10: rate limits ----------


def test_the_301st_request_from_one_ip_gets_429_and_another_ip_still_gets_302(mode, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_BACKEND", "postgres")  # AC10 reads the counter row
    browser = api()
    for _ in range(300):
        assert visit("/diwali-mix", browser).status_code == 302
    refused = visit("/diwali-mix", browser)
    assert refused.status_code == 429 and refused.headers["retry-after"] == "61"  # sliding window: 1 s into the next minute
    assert (refused.headers["ratelimit-limit"], refused.headers["ratelimit-remaining"]) == ("300", "0")
    assert one("SELECT hits FROM rate_limits WHERE key = 'ip:testclient'") == 301  # AC10

    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"testclient"})  # as if behind our proxy
    assert visit("/diwali-mix", browser, **{"X-Forwarded-For": "49.36.10.8"}).status_code == 302  # another IP
    assert saved_clicks(mode) == 301  # 300 + the other IP's; the refused one isn't a click


def test_one_link_is_limited_across_all_ips(monkeypatch):
    monkeypatch.setattr(rate_limit, "REDIRECT_CODE", rate_limit.Rule("code", 3, 60, fail_open=True))  # 5,000 in real life
    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"testclient"})
    for n in range(3):
        assert visit("/dw", **{"X-Forwarded-For": f"10.0.0.{n}"}).status_code == 302
    assert visit("/dw", **{"X-Forwarded-For": "10.0.0.9"}).status_code == 429  # a new IP, but the link is busy
    assert visit("/diwali-mix", **{"X-Forwarded-For": "10.0.0.9"}).status_code == 302  # other links are fine


def test_a_broken_limiter_lets_the_click_through(mode, monkeypatch):
    async def down(*args):
        raise ConnectionError("limiter store is down")

    monkeypatch.setattr(rate_limit, "_count_in_redis", down)
    monkeypatch.setattr(rate_limit, "_count_in_postgres", down)
    response = visit("/diwali-mix")
    assert response.status_code == 302 and "ratelimit-limit" not in response.headers  # FR-RL4: fail open


# ---------- FR-R4: the + preview ----------


def test_the_preview_page_shows_where_it_goes_and_who_made_it(mode):
    page = visit("/diwali-mix+")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert SPOTIFY in page.text and "Snip Test Co" in page.text and "@sniptest.in" in page.text
    assert 'href="http://localhost:8000/diwali-mix"' in page.text  # continuing goes through the link: counted then
    assert "Continue to open.spotify.com" in page.text
    assert saved_clicks(mode) == 0  # looking isn't clicking
    assert visit("/diwali-mx+").status_code == 404
    signed_in("meera@sniptest.in").delete("/links/1")
    assert visit("/diwali-mix+").status_code == 410


def test_the_preview_page_escapes_the_destination(mode):
    sql("UPDATE links SET destination = :d WHERE id = 2", d='https://example.com/sale?a=1&b="<script>"')
    page = visit("/dw+")
    assert "<script>" not in page.text and "&amp;b=&quot;&lt;script&gt;&quot;" in page.text


# ---------- The API's own paths stay the API's ----------


def test_api_paths_still_work_and_can_never_be_short_links():
    assert api().get("/health").status_code == 200
    assert api().get("/docs").status_code == 200
    assert api().get("/openapi.json").status_code == 200
    for path in app.openapi()["paths"]:
        first = path.strip("/").split("/")[0]
        assert first.lower() in RESERVED or not CODE_SHAPE.fullmatch(first), f"{path}: a link could take '{first}'"


# ---------- Row-level security on clicks ----------


def test_only_the_system_adds_clicks_and_nobody_changes_them():
    row = {"h": "a" * 32}
    with pytest.raises(Exception, match="row-level security"):
        as_app("INSERT INTO clicks(company_id, link_id, ip_hash) VALUES (1, 1, :h)", company=1, user=2, role="coordinator", **row)
    assert as_app("INSERT INTO clicks(company_id, link_id, ip_hash) VALUES (1, 1, :h)", company=1, role=SYSTEM, **row) == 1
    with pytest.raises(Exception, match="row-level security"):  # not into another company's link
        as_app("INSERT INTO clicks(company_id, link_id, ip_hash) VALUES (2, 4, :h)", company=1, role=SYSTEM, **row)
    for statement in ["UPDATE clicks SET referrer = 'x'", "DELETE FROM clicks"]:
        with pytest.raises(Exception, match="permission denied"):
            as_app(statement, company=1, role=SYSTEM)


def test_people_see_the_clicks_of_links_they_can_see_and_no_others():
    sql("INSERT INTO clicks(company_id, link_id, ip_hash) VALUES (1, 1, :h), (1, 3, :h), (2, 4, :h)", h="b" * 32)
    seen = lambda **who: as_app("SELECT count(*) FROM clicks", **who)[0][0]  # noqa: E731
    assert seen(company=1, user=3, role="member") == 2  # Dev, in the workspace
    assert seen(company=1, user=2, role="coordinator") == 2
    assert seen(company=1, user=1, role="admin") == 0  # admins aren't in workspaces, so they see no links
    assert seen(company=2, role=SYSTEM) == 1  # Other Co: only its own
    assert seen() == 0  # nobody said who's asking: nothing


def test_the_lookup_function_answers_one_code_and_nothing_more():
    assert as_app("SELECT * FROM snip_link_by_code('DW')") == [(2, 1, "https://example.com/sale", False)]
    assert as_app("SELECT * FROM snip_link_by_code('nope')") == []
    assert as_app("SELECT count(*) FROM links")[0][0] == 0  # the table itself stays closed without a context


# ---------- Reading the request ----------


@pytest.mark.parametrize("agent, device", [
    (IPHONE_INSTAGRAM, "iOS"), (ANDROID_CHROME, "Android"), (CUBOT_PHONE, "Android"), (WINDOWS_CHROME, "Windows"),
    (MAC_SAFARI, "macOS"), ("Mozilla/5.0 (X11; Linux x86_64) Firefox/126.0", "Linux"),
    ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) Chrome/125.0", "Other"), ("curl/8.7.1", "Other"),
])
def test_devices(agent, device):
    assert clicks.device_of(agent) == device


@pytest.mark.parametrize("agent, bot", [
    (WHATSAPP_PREVIEW, True), (FACEBOOK_PREVIEW, True), (SLACK_PREVIEW, True), ("Twitterbot/1.0", True),
    ("TelegramBot (like TwitterBot)", True), ("Mozilla/5.0 (compatible; Googlebot/2.1)", True),
    (IPHONE_INSTAGRAM, False), (CUBOT_PHONE, False), (ANDROID_CHROME, False), ("k6/0.52.0 (https://k6.io/)", False),
])
def test_bots(agent, bot):
    assert clicks.is_bot(agent) is bot  # a load-test tool counts as a person: its clicks are the point


@pytest.mark.parametrize("referer, agent, source", [
    ("https://l.instagram.com/?u=x", "", "instagram"), ("https://m.facebook.com/", "", "facebook"),
    ("https://web.whatsapp.com/", "", "whatsapp"), ("https://t.co/abc", "", "x"), ("https://www.google.com/", "", "google"),
    ("https://news.google.co.in/", "", "google"), ("https://www.acme.in/offers", "", "acme.in"),
    ("", IPHONE_INSTAGRAM, "instagram"), ("", "Mozilla/5.0 [FBAN/FBIOS;FBAV/460.0]", "facebook"), ("", ANDROID_CHROME, "direct"),
    ("not a url at all", "", "direct"), ("https://notgoogle.com/", "", "notgoogle.com"),
])
def test_referrers(referer, agent, source):
    assert clicks.referrer_of(referer, agent) == source


def test_the_country_is_believed_only_from_our_proxy(monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "postgres")
    monkeypatch.setattr(config, "COUNTRY_HEADER", "CF-IPCountry")
    visit("/dw", **{"CF-IPCountry": "IN"})  # straight from the visitor: could be anything
    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"testclient"})
    visit("/dw", **{"CF-IPCountry": "in"})  # from our proxy
    visit("/dw", **{"CF-IPCountry": "XX"})  # the proxy didn't know
    visit("/dw", **{"CF-IPCountry": "India"})  # not a country code
    assert [r[0] for r in sql("SELECT country FROM clicks ORDER BY id")] == [None, "IN", None, None]
