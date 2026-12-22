"""Route: the public redirect (PRD v1.1 section 9). No sign-in, no Snip page: just a 302.

    GET  /{code}     → 302 to the link's destination (and the click is saved)
    HEAD /{code}     → the same 302, not counted (FR-R7)
    GET  /{code}+    → the preview page: where it goes and which company made it (FR-R4); not counted
    unknown code → 404 page (never cached) · link in Trash → 410 page · over a limit → 429 page + Retry-After

The steps, in the PRD's order (services/links/redirects.py explains the lookup and its cache):
    1. rate limit    the visitor's IP: 300 a minute (IPv6: per /64); the code, from all IPs: 5,000 a minute.
                     One limiter call for both. If the limiter fails, the click goes ahead (FR-RL4). The first
                     time in a minute a link goes over its limit, its coordinators get an alert (Phase 10).
    2. find          the link by its code
    3. record        the click: INSERT before the 302 (postgres mode), or sent to Kafka and confirmed (redis mode;
                     buffered in the API if Kafka is down, FR-MQ4). A click that can't be saved or buffered is
                     logged and counted; the visitor still gets the 302 (FR-R6).
    4. 302 Found     Cache-Control: private, max-age=90. Never 301: browsers keep a 301 forever, so later
                     clicks would never reach us (lost from the counts) and the destination couldn't change.

main.py adds this router LAST: /{code} matches any one path segment, so every API route (/health, /links,
/auth …) must be matched before it. Those words are reserved too, so no link can take them (services/links/links.py).
"""

import re

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from middleware.logs import get_logger
from services import rate_limit
from services.auth import pages
from services.links import alerts, clicks, redirects

router = APIRouter(tags=["redirect"])
log = get_logger("routes.links.redirects")

# The shape every code has (migration 0013's links_code_shape): anything else can't be a link, so it gets
# its 404 without a lookup.
CODE_SHAPE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}[A-Za-z0-9])?")


async def alert_coordinators(code: str, rule: rate_limit.Rule) -> None:
    """The PRD's "Coordinator sees an alert": saved for the link's workspace coordinators (services/links/alerts.py)."""
    try:
        target = await redirects.find(code)  # cached in redis mode: the link was busy a moment ago
    except Exception:
        log.exception("Couldn't look up link code %r for its limit alert", code)
        return
    if target is not None:
        await alerts.link_over_limit(target.link_id, target.company_id, rule)


@router.api_route("/{code}", methods=["GET", "HEAD"], include_in_schema=False)
async def follow(code: str, request: Request) -> Response:
    preview = code.endswith("+")
    if preview:
        code = code[:-1]
    well_formed = CODE_SHAPE.fullmatch(code) is not None

    # 1. Rate limits. The code is counted only when it could be a code, so random paths add no counters.
    checks = [(rate_limit.REDIRECT_IP, rate_limit.client_ip(request))]
    if well_formed:
        checks.append((rate_limit.REDIRECT_CODE, code.lower()))
    decisions = await rate_limit.check_all(*checks)
    request.state.rate_limit = rate_limit.tightest(decisions)  # → RateLimit-* headers (main.py)
    over = [d for d in decisions if not d.allowed]
    if over:
        for d in over:  # once a minute, on the first refusal, not for every refused request
            if d.rule.prefix == rate_limit.REDIRECT_CODE.prefix and d.hits == d.rule.limit + 1:
                log.warning("Link code %r is over %d requests a minute: refusing it until the minute ends", code, d.rule.limit)
                await alert_coordinators(code, d.rule)
        return pages.too_many_page(max(d.reset_after for d in over))

    # 2. Which link?
    if not well_formed:
        return pages.not_found_page(code)
    try:
        target = await redirects.find(code)
    except Exception:  # Postgres can't be reached and the answer wasn't cached: nothing to send them to
        log.exception("Couldn't look up link code %r", code)
        return pages.unavailable_page()
    if target is None:
        return pages.not_found_page(code)
    if target.in_trash:
        return pages.gone_page(code)

    if preview:
        try:
            company, domain = await redirects.company_of(target.company_id)
        except Exception:
            log.exception("Couldn't load the company for link %s's preview", target.link_id)
            return pages.unavailable_page()
        return pages.preview_page(code, target.destination, company, domain)

    # 3. The click. HEAD requests (link checkers, some previews) aren't clicks; bots are saved as bots.
    if request.method == "GET":
        await clicks.record(clicks.describe(request, target.link_id, target.company_id))

    # 4. Off they go.
    return RedirectResponse(target.destination, status_code=302, headers={"Cache-Control": "private, max-age=90"})
