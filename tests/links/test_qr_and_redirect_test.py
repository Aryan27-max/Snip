"""Phase 11: QR codes (PRD v1.1 FR-Q1–Q3, AC12) and "Test the redirect" (FR-Q4), including the guard that
stops the destination check from opening private or local addresses (services/links/destination_check.py).

The world (on top of tests/helpers.py: 1 Riya admin, 2 Meera coordinator, 3 Dev member, 4 Olga admin of
company 2, 5 Ina invited):
    6 Vik viewer (in Diwali)   7 Leela viewer (in no workspace)   8 Omar coordinator, company 2
    workspace 1 "Diwali" (Meera): Dev member, Vik viewer
        link 1 dev-ig → https://acme.in/dev-ig (Dev's)

No test here touches the internet: the destination check's DNS lookup (_resolve) and request (_send) are
replaced wherever a test would reach a real website.
"""

import asyncio
import struct
import zlib

import httpx
import pytest
import zxingcpp

import config
from database.redis import close_redis
from helpers import api, as_user, one, sql
from services import rate_limit
from services.links import clicks, destination_check
from services.links.links import short_url

RIYA, MEERA, DEV, OLGA, INA, VIK, LEELA, OMAR = range(1, 9)
DIWALI, DEV_IG = 1, 1
PUBLIC = "93.184.215.14"  # a public address (example.com's), only ever handed to the fake _send


@pytest.fixture(autouse=True)
def world(monkeypatch):
    monkeypatch.setattr(rate_limit, "_now", lambda: 1_800_000_000.0)  # a steady limiter minute
    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"testclient"})  # so a test can act as a visitor's IP
    sql("INSERT INTO users(company_id, role_id, full_name, email, is_active) VALUES "
        "(1, 4, 'Vik Rao', 'vik@sniptest.in', true), (1, 4, 'Leela Menon', 'leela@sniptest.in', true), "
        "(2, 2, 'Omar Ali', 'omar@otherco.in', true)")
    body = {"name": "Diwali", "members": [{"user_id": DEV, "role": "member"}, {"user_id": VIK, "role": "viewer"}]}
    assert api().post("/workspaces", headers=as_user(MEERA), json=body).status_code == 201
    made = api().post("/links", headers=as_user(DEV), json={"workspace_id": DIWALI, "destination": "https://acme.in/dev-ig", "alias": "dev-ig"})
    assert made.status_code == 201, made.text


@pytest.fixture
def fake_web(monkeypatch):
    """The internet, faked: every name is PUBLIC, and every page is a 200 HTML page with a title.
    `seen` records each (scheme, host, address, url) the check really asked for."""
    seen = []

    async def resolve(host, port):
        return [PUBLIC]

    async def send(client, scheme, host, address, url):
        seen.append((scheme, host, address, url))
        return 200, {"content-type": "text/html; charset=utf-8"}, b"<html><head><title> Dev &amp; Diwali\n deals </title></head></html>"

    monkeypatch.setattr(destination_check, "_resolve", resolve)
    monkeypatch.setattr(destination_check, "_send", send)
    return seen


def call(method: str, who: int, path: str, **kwargs):
    return api().request(method, path, headers=as_user(who), **kwargs)


def visit(code: str, ip: str = "49.37.12.8"):
    return api().get(f"/{code}", headers={"X-Forwarded-For": ip}, follow_redirects=False)


def trace(who: int = DEV, link: int = DEV_IG, ip: str = "49.37.12.8") -> list[dict]:
    response = api().post(f"/links/{link}/test-redirect", headers={**as_user(who), "X-Forwarded-For": ip})
    assert response.status_code == 200, response.text
    return response.json()["steps"]


def in_redis(work):
    async def run():
        try:
            return await work()
        finally:
            await close_redis()

    return asyncio.run(run())


def decode_png(data: bytes) -> str:
    """Reads the QR in a PNG back to its text, as a phone camera would (AC12). The PNG is unpacked with the
    standard library (segno writes 1-bit greyscale) and handed to the zxing decoder as plain pixels."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    position, chunks = 8, {}
    while position < len(data):
        length, kind = struct.unpack(">I4s", data[position:position + 8])
        chunks.setdefault(kind, b"")
        chunks[kind] += data[position + 8:position + 8 + length]
        position += 12 + length
    width, height, depth, colour = struct.unpack(">IIBB", chunks[b"IHDR"][:10])
    assert (depth, colour) == (1, 0), "expected a 1-bit greyscale PNG"
    raw, stride = zlib.decompress(chunks[b"IDAT"]), (width + 7) // 8
    rows, previous = [], bytearray(stride)
    for y in range(height):
        kind, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):  # undo the PNG row filter (1 byte per pixel group)
            left, up = line[x - 1] if x else 0, previous[x]
            upleft = previous[x - 1] if x else 0
            if kind == 1:
                line[x] = (line[x] + left) & 255
            elif kind == 2:
                line[x] = (line[x] + up) & 255
            elif kind == 3:
                line[x] = (line[x] + (left + up) // 2) & 255
            elif kind == 4:
                p = left + up - upleft
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - upleft)
                line[x] = (line[x] + (left if pa <= pb and pa <= pc else up if pb <= pc else upleft)) & 255
        rows.append(bytes(255 if line[x // 8] >> (7 - x % 8) & 1 else 0 for x in range(width)))
        previous = line
    pixels = memoryview(b"".join(rows)).cast("B", (height, width))
    [found] = zxingcpp.read_barcodes(pixels)
    return found.text


# ---------- QR codes ----------


def test_ac12_the_qr_png_holds_the_short_link_not_the_destination():
    response = call("GET", DEV, f"/links/{DEV_IG}/qr.png")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "private, no-store"
    assert decode_png(response.content) == short_url("dev-ig") != "https://acme.in/dev-ig"
    width = struct.unpack(">I", response.content[16:20])[0]
    assert width >= 1200  # print size (FR-Q2)


def test_changing_the_destination_keeps_the_same_qr_so_printed_codes_keep_working():
    before = call("GET", DEV, f"/links/{DEV_IG}/qr.png").content
    assert call("PATCH", DEV, f"/links/{DEV_IG}", json={"destination": "https://acme.in/new-sale"}).status_code == 200
    assert call("GET", DEV, f"/links/{DEV_IG}/qr.png").content == before


def test_the_svg_is_a_standalone_image_that_cannot_run_scripts():
    response = call("GET", VIK, f"/links/{DEV_IG}/qr.svg")  # a Viewer of the workspace may download it too
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    text = response.text
    assert text.startswith("<svg") and f"<title>{short_url('dev-ig')}</title>" in text and "<script" not in text
    assert 'fill="#fff"' in text or "#fff" in text  # a white background, so it scans on dark posters


def test_download_asks_the_browser_to_save_a_named_file():
    response = call("GET", DEV, f"/links/{DEV_IG}/qr.png?download=true")
    assert response.headers["content-disposition"] == 'attachment; filename="snip-dev-ig-qr.png"'
    assert call("GET", DEV, f"/links/{DEV_IG}/qr.svg").headers["content-disposition"].startswith("inline;")


def test_only_people_who_can_see_the_link_get_its_qr():
    assert call("GET", LEELA, f"/links/{DEV_IG}/qr.png").status_code == 404  # not in the workspace
    assert call("GET", OMAR, f"/links/{DEV_IG}/qr.png").status_code == 404  # another company
    assert api().get(f"/links/{DEV_IG}/qr.png").status_code == 401  # signed out


def test_a_link_in_trash_has_no_qr():
    assert call("DELETE", DEV, f"/links/{DEV_IG}").status_code == 200
    response = call("GET", DEV, f"/links/{DEV_IG}/qr.png")
    assert (response.status_code, response.json()["error"]) == (409, "LINK_IN_TRASH")


def test_a_qr_scan_is_a_normal_click(fake_web):
    """FR-Q3: the camera opens the short link, which is a plain GET: same 302, same counting."""
    text = decode_png(call("GET", DEV, f"/links/{DEV_IG}/qr.png").content)
    code = text.rsplit("/", 1)[1]
    response = visit(code)
    assert (response.status_code, response.headers["location"]) == (302, "https://acme.in/dev-ig")
    assert "1 of 300 in the last minute" in trace()[1]["text"]  # counted like any click


# ---------- Test the redirect ----------


def test_the_trace_shows_every_step_and_counts_nothing(fake_web):
    visit("dev-ig")  # one real click first: the counters show 1
    queued_before = in_redis(clicks.waiting) if config.REDIRECT_MODE == "redis" else 0
    saved_before = one("SELECT count(*) FROM clicks")

    steps = trace()
    assert [s["kind"] for s in steps] == ["request", "rate_limit", "rate_limit", "lookup", "redirect", "click", "destination"]
    assert steps[0]["text"] == f"GET {short_url('dev-ig')}"
    assert "IP 49.37.x.x: 1 of 300 in the last minute" in steps[1]["text"] and steps[1]["ok"] is True  # the address is masked
    assert "all visitors: 1 of 5,000" in steps[2]["text"]
    assert steps[4] == {**steps[4], "ok": True, "text": "302 → https://acme.in/dev-ig", "location": "https://acme.in/dev-ig"}
    assert steps[5]["text"] == "Click not recorded: test runs are not counted"
    assert steps[6]["ok"] is True and steps[6]["status"] == 200
    assert steps[6]["text"] == "Destination answered 200 OK · page title “Dev & Diwali deals”"
    assert all(a["ms"] <= b["ms"] for a, b in zip(steps, steps[1:]))  # timings only go up

    # Nothing was counted: no click, and the visitor's limit wasn't used up.
    assert one("SELECT count(*) FROM clicks") == saved_before
    if config.REDIRECT_MODE == "redis":
        assert in_redis(clicks.waiting) == queued_before
    again = trace()
    assert "1 of 300" in again[1]["text"] and "1 of 5,000" in again[2]["text"]  # still 1: the first trace added nothing
    assert fake_web[:1] == [("https", "acme.in", PUBLIC, "https://acme.in/dev-ig")]  # asked once, at the address it checked


def test_the_trace_says_where_the_link_was_found(fake_web, monkeypatch):
    monkeypatch.setattr(config, "REDIRECT_MODE", "redis")
    assert "Postgres" in trace()[3]["text"]
    assert "Postgres" in trace()[3]["text"]  # a test run doesn't fill the cache
    visit("dev-ig")  # a real click does
    assert trace()[3]["text"] == "Link found in the Redis cache (no Postgres call)"
    monkeypatch.setattr(config, "REDIRECT_MODE", "postgres")
    assert trace()[3]["text"] == "Link found in Postgres (unique index on code)"


def test_over_the_limit_the_trace_stops_where_a_visitor_would_get_429(fake_web, monkeypatch):
    monkeypatch.setattr(rate_limit, "REDIRECT_IP", rate_limit.Rule("ip", 2, 60, fail_open=True))  # 300 really
    visit("dev-ig"), visit("dev-ig")
    steps = trace()
    assert [s["kind"] for s in steps] == ["request", "rate_limit"]
    assert steps[1]["ok"] is False and "2 of 2" in steps[1]["text"] and "429" in steps[1]["text"]
    assert visit("dev-ig", ip="49.37.99.1").status_code == 302  # someone else is fine
    assert fake_web == []  # stopped before the destination


def test_a_link_in_trash_traces_to_410(fake_web):
    assert call("DELETE", DEV, f"/links/{DEV_IG}").status_code == 200
    steps = trace()
    assert steps[-1] == {**steps[-1], "kind": "lookup", "ok": False, "text": "Link is in Trash: a visitor gets 410 Gone."}
    assert fake_web == []


def test_a_destination_on_a_private_address_is_not_opened(monkeypatch):
    sql("UPDATE links SET destination = 'http://169.254.169.254/latest/meta-data' WHERE id = :id", id=DEV_IG)

    async def never(*args):
        raise AssertionError("the check must not connect")

    monkeypatch.setattr(destination_check, "_send", never)
    last = trace()[-1]
    assert last["kind"] == "destination" and last["ok"] is False
    assert last["text"].startswith("Not checked: 169.254.169.254 points to a private or local address")


def test_who_may_run_it_and_how_often(fake_web):
    assert trace(who=VIK)[0]["kind"] == "request"  # anyone who can see the link, a Viewer too
    assert api().post(f"/links/{DEV_IG}/test-redirect", headers=as_user(LEELA)).status_code == 404
    assert api().post(f"/links/{DEV_IG}/test-redirect", headers=as_user(OMAR)).status_code == 404
    cookie_only = {"Cookie": as_user(DEV)["Cookie"]}  # another website can't make the CSRF header
    assert api().post(f"/links/{DEV_IG}/test-redirect", headers=cookie_only).json()["error"] == "CSRF_FAILED"

    for _ in range(9):  # Vik used 1 of his 10; Dev has all 10
        trace(who=VIK)
    over = api().post(f"/links/{DEV_IG}/test-redirect", headers=as_user(VIK))
    assert (over.status_code, over.json()["error"]) == (429, "TOO_MANY_REQUESTS")
    assert "retry-after" in over.headers
    assert trace(who=DEV)[0]["kind"] == "request"  # per person


# ---------- The destination check's guard (services/links/destination_check.py) ----------


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://10.1.2.3/", "http://192.168.1.1/router", "http://172.16.0.1/",
    "http://169.254.169.254/latest/meta-data", "http://100.64.0.1/", "http://[::1]/", "http://[fe80::1]/",
    "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/", "http://2130706433/", "http://0x7f.1/",
])
def test_private_local_and_reserved_addresses_are_never_opened(url, monkeypatch):
    async def never(*args):
        raise AssertionError(f"connected for {url}")

    monkeypatch.setattr(destination_check, "_send", never)
    result = asyncio.run(destination_check.check(url))
    assert result.ok is False and result.problem.startswith("Not checked:"), result


@pytest.mark.parametrize("url, words", [
    ("https://acme.in:8443/", "standard port (443 for https)"),
    ("http://acme.in:5432/", "standard port (80 for http)"),
    ("ftp://acme.in/file", "Only http and https"),
])
def test_other_schemes_and_ports_are_not_checked(url, words, fake_web):
    result = asyncio.run(destination_check.check(url))
    assert words in result.problem and fake_web == []


def test_a_name_with_any_private_address_is_refused(monkeypatch):
    async def resolve(host, port):
        return [PUBLIC, "10.0.0.7"]  # one public answer isn't enough: we might be given the other one

    monkeypatch.setattr(destination_check, "_resolve", resolve)
    result = asyncio.run(destination_check.check("https://half-private.example/"))
    assert "private or local address" in result.problem


def test_every_redirect_hop_is_checked_again(monkeypatch):
    sent = []

    async def resolve(host, port):
        return {"public.example": [PUBLIC], "inside.example": ["10.0.0.5"]}[host]

    async def send(client, scheme, host, address, url):
        sent.append(url)
        return 302, {"location": "http://inside.example/admin"}, b""

    monkeypatch.setattr(destination_check, "_resolve", resolve)
    monkeypatch.setattr(destination_check, "_send", send)
    result = asyncio.run(destination_check.check("https://public.example/go"))
    assert sent == ["https://public.example/go"]  # the second hop was never asked for
    assert "inside.example points to a private or local address" in result.problem and result.hops == 1


def test_too_many_redirects_and_slow_sites_end_the_check(monkeypatch, fake_web):
    async def loop(client, scheme, host, address, url):
        return 301, {"location": url}, b""

    monkeypatch.setattr(destination_check, "_send", loop)
    result = asyncio.run(destination_check.check("https://acme.in/"))
    assert result.problem == "It redirects more than 3 times." and result.hops == 3

    async def slow(*args):
        await asyncio.sleep(1)

    monkeypatch.setattr(destination_check, "_send", slow)
    monkeypatch.setattr(destination_check, "TIMEOUT_SECONDS", 0.05)
    assert "didn't answer within" in asyncio.run(destination_check.check("https://acme.in/")).problem


def test_the_request_goes_to_the_checked_address_with_the_real_name_for_host_and_tls():
    """Rule 3 (no DNS rebinding): the URL holds the address we checked; Host and SNI carry the name."""
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<title>Hi</title>" + b"x" * 200_000)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await destination_check._send(client, "https", "acme.in", PUBLIC, "https://acme.in/sale?utm=1")

    status, headers, body = asyncio.run(run())
    [request] = asked
    assert str(request.url) == f"https://{PUBLIC}/sale?utm=1"
    assert request.headers["host"] == "acme.in" and request.extensions["sni_hostname"] == "acme.in"
    assert "cookie" not in request.headers and "authorization" not in request.headers
    assert status == 200 and len(body) <= destination_check.READ_LIMIT  # 64 KB at most, however big the page
    assert destination_check._title(body) == "Hi"
