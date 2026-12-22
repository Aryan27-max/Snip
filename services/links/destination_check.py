"""Does a link's destination answer? The last step of "Test the redirect" (PRD v1.1 FR-Q4).

Our SERVER opens the destination, and whoever owns a link can type any URL as its destination. Done
naively, that lets someone use Snip to reach places only Snip can reach (server-side request forgery):
http://169.254.169.254/ (cloud machine secrets), http://localhost:5432 (our database), a 10.x office
router. So every request here goes through these rules:

    1. http or https, on the standard port only (80 / 443): no probing of other services
    2. the host name is looked up in DNS first, and EVERY address it gives must be public. A private
       (10.x, 192.168.x), local (127.x, ::1), link-local (169.254.x), carrier (100.64.x) or reserved
       address means "not checked"
    3. we connect to the exact address we checked, not to the name again. Otherwise the name's owner could
       answer "public" to our check and "127.0.0.1" a moment later, when we connect (DNS rebinding).
       For HTTPS the name still goes in the TLS handshake (SNI), so the certificate is checked as usual
    4. redirects are followed by hand, at most MAX_HOPS, and every hop goes through 1–3 again
    5. a short timeout, and at most READ_LIMIT bytes read: enough for the page title
    6. no cookies, no credentials, no proxy settings from the environment

The answer is shown as text on the link page (React escapes it), never as HTML.
"""

import asyncio
import html
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from middleware.logs import get_logger

log = get_logger("services.links.destination_check")

TIMEOUT_SECONDS = 3.0  # for the whole check, every hop included
READ_LIMIT = 64 * 1024
MAX_HOPS = 3
PORTS = {"http": 80, "https": 443}
USER_AGENT = "SnipLinkCheck/1.0 (Snip's 'Test the redirect'; not a visitor)"
TITLE = re.compile(rb"<title[^>]*>(.*?)</title", re.IGNORECASE | re.DOTALL)


@dataclass
class Result:
    ok: bool  # it answered with a status below 400
    status: int | None = None  # the last HTTP status
    title: str | None = None  # the page's <title>, if it's an HTML page
    url: str | None = None  # where we ended up, after any redirects
    hops: int = 0  # redirects followed
    problem: str | None = None  # why it wasn't checked or didn't answer, in plain words


class NotChecked(Exception):
    """A rule above refused this address: we never connected."""


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and ip.ipv4_mapped:  # ::ffff:127.0.0.1 is 127.0.0.1
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def _resolve(host: str, port: int) -> list[str]:
    """Every address the name points to. A test replaces this to stay off the internet."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


async def _public_address(url: str) -> tuple[str, str, int, str]:
    """Rules 1 and 2. Returns (scheme, host, port, the address to connect to), or raises NotChecked."""
    parts = urlsplit(url)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if scheme not in PORTS or not host:
        raise NotChecked("Only http and https addresses are checked.")
    try:
        port = parts.port or PORTS[scheme]
    except ValueError as exc:
        raise NotChecked("The address has an invalid port.") from exc
    if port != PORTS[scheme]:
        raise NotChecked(f"Snip only checks destinations on the standard port ({PORTS[scheme]} for {scheme}).")
    try:
        addresses = [str(ipaddress.ip_address(host))]  # already an IP address
    except ValueError:
        try:
            addresses = await _resolve(host, port)
        except OSError as exc:
            raise NotChecked(f"{host} doesn't exist (no DNS answer).") from exc
    if not addresses or not all(_is_public(a) for a in addresses):
        raise NotChecked(f"{host} points to a private or local address, so Snip doesn't open it from its server.")
    return scheme, host, port, addresses[0]


async def _send(client: httpx.AsyncClient, scheme: str, host: str, address: str, url: str) -> tuple[int, dict, bytes]:
    """Rule 3: connect to `address` (checked), ask for `url`'s path with Host: <host>. Returns status, headers,
    and up to READ_LIMIT bytes of the body. A test replaces this to stay off the internet."""
    parts = urlsplit(url)
    literal = f"[{address}]" if ":" in address else address
    target = f"{scheme}://{literal}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")
    request = client.build_request(
        "GET", target, headers={"Host": host, "User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.5"},
        extensions={"sni_hostname": host} if scheme == "https" else {},
    )
    response = await client.send(request, stream=True)
    try:
        body = b""
        if "html" in response.headers.get("content-type", ""):
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) >= READ_LIMIT:
                    break
        return response.status_code, dict(response.headers), body[:READ_LIMIT]
    finally:
        await response.aclose()


def _title(body: bytes) -> str | None:
    found = TITLE.search(body)
    if not found:
        return None
    words = " ".join(html.unescape(found.group(1).decode("utf-8", "replace")).split())
    return (words[:117] + "…") if len(words) > 120 else (words or None)


async def check(url: str) -> Result:
    """Never raises: every outcome is a Result to show."""
    hops = 0
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=TIMEOUT_SECONDS) as client:
                while True:
                    scheme, host, _port, address = await _public_address(url)
                    status, headers, body = await _send(client, scheme, host, address, url)
                    location = headers.get("location")
                    if status in (301, 302, 303, 307, 308) and location:
                        if hops == MAX_HOPS:
                            return Result(False, status, url=url, hops=hops, problem=f"It redirects more than {MAX_HOPS} times.")
                        url, hops = urljoin(url, location), hops + 1
                        continue
                    return Result(status < 400, status, _title(body), url, hops)
    except NotChecked as exc:
        return Result(False, url=url, hops=hops, problem=f"Not checked: {exc}")
    except TimeoutError:
        return Result(False, url=url, hops=hops, problem=f"The destination didn't answer within {TIMEOUT_SECONDS:g} seconds.")
    except httpx.ConnectError as exc:
        certificate = "CERTIFICATE" in str(exc).upper()
        return Result(False, url=url, hops=hops, problem="Its HTTPS certificate isn't valid." if certificate else "Couldn't connect to it.")
    except httpx.HTTPError as exc:
        return Result(False, url=url, hops=hops, problem=f"It didn't answer properly ({type(exc).__name__}).")
    except Exception:
        log.exception("Destination check of %r failed unexpectedly", url)
        return Result(False, url=url, hops=hops, problem="Snip couldn't check it this time.")


async def timed(url: str) -> tuple[Result, float]:
    """check(), and how long it took in milliseconds."""
    started = time.perf_counter()
    result = await check(url)
    return result, (time.perf_counter() - started) * 1000
