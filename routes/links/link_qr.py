"""Routes: QR codes and "Test the redirect" (PRD v1.1 section 10, FR-Q1–Q4, AC12).

    GET  /links/{id}/qr.png            → a print-size PNG of the SHORT link (?download=true: as a file)
    GET  /links/{id}/qr.svg            → the same as SVG
    POST /links/{id}/test-redirect     → what our server does for this link, step by step, with timings:
                                         rate-limit counters, where the link was found, the 302, and whether
                                         the destination answers. Nothing is counted: no click, no rate-limit
                                         hit on the redirect counters (FR-Q4: "Test runs are not counted")

Who: anyone who can see the link (row-level security decides; a link you can't see is a 404). A link in
Trash has no QR (it would be printed and not work); its redirect test shows the 410 a visitor gets.

The test opens the destination from OUR server, so it has its own limit (10 a minute per person) and every
request it makes goes through services/links/destination_check.py, which never opens private or local addresses.
"""

import ipaddress
import time
from http import HTTPStatus

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.db import get_db
from database.models import User
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from routes.links.links import can_see_links, get_link
from services import rate_limit
from services.links import destination_check, qr, redirects
from services.links.links import short_url

router = APIRouter(prefix="/links", tags=["links"])
log = get_logger("routes.links.link_qr")

IMAGE_HEADERS = {
    "Cache-Control": "private, no-store",  # who can see the link can change; don't keep copies around
    "X-Content-Type-Options": "nosniff",
    # An SVG opened on its own is a document: this one has no scripts, and this makes sure none would run.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
}


async def _qr_link(db: AsyncSession, link_id: int):
    link = await get_link(db, link_id)
    if link.deleted_at is not None:
        raise AppError(409, "LINK_IN_TRASH", "This link is in Trash, so it has no QR code. Restore it first.")
    return link


def _image(body: bytes, media_type: str, filename: str, download: bool) -> Response:
    disposition = f'{"attachment" if download else "inline"}; filename="{filename}"'
    return Response(body, media_type=media_type, headers={**IMAGE_HEADERS, "Content-Disposition": disposition})


@router.get("/{link_id}/qr.png")
async def qr_png(link_id: int, download: bool = False, me: User = Depends(can_see_links), db: AsyncSession = Depends(get_db)):
    try:
        link = await _qr_link(db, link_id)
        return _image(qr.png(short_url(link.code)), "image/png", f"snip-{link.code}-qr.png", download)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "making a QR code", exc) from exc


@router.get("/{link_id}/qr.svg")
async def qr_svg(link_id: int, download: bool = False, me: User = Depends(can_see_links), db: AsyncSession = Depends(get_db)):
    try:
        link = await _qr_link(db, link_id)
        return _image(qr.svg(short_url(link.code)), "image/svg+xml", f"snip-{link.code}-qr.svg", download)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "making a QR code", exc) from exc


def _masked(key: str) -> str:
    """49.37.12.8 → 49.37.x.x: enough to recognise, not the whole address. (IPv6 keys are already a /64.)"""
    try:
        ip = ipaddress.ip_address(key)
    except ValueError:
        return key
    if ip.version == 4:
        a, b, _, _ = key.split(".")
        return f"{a}.{b}.x.x"
    return key


@router.post("/{link_id}/test-redirect")
async def test_redirect(link_id: int, request: Request, me: User = Depends(can_see_links), db: AsyncSession = Depends(get_db)):
    await rate_limit.enforce(request, (rate_limit.REDIRECT_TEST, str(me.id)))
    try:
        link = await get_link(db, link_id)
        code, url = link.code, short_url(link.code)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "loading the link to test", exc) from exc
    # Done with the database for this request: give the connection back before the slow part (up to 3 s).
    await db.rollback()

    started = time.perf_counter()
    steps: list[dict] = []

    def step(kind: str, ok: bool | None, text: str, **extra) -> None:
        steps.append({"kind": kind, "ok": ok, "ms": round((time.perf_counter() - started) * 1000, 1), "text": text, **extra})

    def answer() -> dict:
        return {"short_url": url, "redirect_mode": config.REDIRECT_MODE, "rate_limit_backend": config.RATE_LIMIT_BACKEND, "steps": steps}

    step("request", None, f"GET {url}")

    # 1. Rate limits: read, not counted.
    store = "Redis" if config.RATE_LIMIT_BACKEND == "redis" else "Postgres"
    ip = rate_limit.client_ip(request)
    ip_hits = await rate_limit.peek(rate_limit.REDIRECT_IP, ip)
    code_hits = await rate_limit.peek(rate_limit.REDIRECT_CODE, code.lower())
    if ip_hits is None or code_hits is None:
        step("rate_limit", None, f"Rate limit couldn't be read from {store} just now. Real clicks still go through (redirect limits fail open).")
    else:
        for rule, hits, who in ((rate_limit.REDIRECT_IP, ip_hits, f"IP {_masked(ip)}"), (rate_limit.REDIRECT_CODE, code_hits, "this link, all visitors")):
            if hits >= rule.limit:
                step("rate_limit", False, f"Over the limit: {store} counter for {who} is at {hits:,} of {rule.limit:,} in the last minute. "
                                          "A real click now gets 429 Too Many Requests.", hits=hits, limit=rule.limit)
                return answer()
            step("rate_limit", True, f"Rate limit OK: {store} counter for {who}: {hits:,} of {rule.limit:,} in the last minute", hits=hits, limit=rule.limit)

    # 2. Which link?
    try:
        target, where = await redirects.find_explained(code)
    except Exception:
        log.exception("Redirect test couldn't look up link %s", link_id)
        step("lookup", False, "Couldn't reach Postgres: a visitor would get 503 Service Unavailable.")
        return answer()
    if target is None:
        step("lookup", False, "Not found: a visitor gets 404.")
        return answer()
    if target.in_trash:
        step("lookup", False, "Link is in Trash: a visitor gets 410 Gone.")
        return answer()
    found = "the Redis cache (no Postgres call)" if where == "redis" else "Postgres (unique index on code)"
    step("lookup", True, f"Link found in {found}")

    # 3, 4. The 302, and the click that isn't saved.
    step("redirect", True, f"302 → {target.destination}", location=target.destination)
    step("click", None, "Click not recorded: test runs are not counted")

    # 5. Does the destination answer?
    result = await destination_check.check(target.destination)
    if result.problem:
        step("destination", False, result.problem)
    else:
        try:
            reason = HTTPStatus(result.status).phrase
        except ValueError:
            reason = ""
        text = f"Destination answered {result.status} {reason}".rstrip()
        if result.hops:
            text += f" after {result.hops} redirect{'s' if result.hops > 1 else ''}"
        if result.title:
            text += f" · page title “{result.title}”"
        step("destination", result.ok, text, status=result.status, title=result.title, final_url=result.url)
    return answer()
