"""Clicks: what we save about each visit to a short link, and the two ways it reaches Postgres (PRD FR-R5–R7).

A click row (migration 0014):
    at         when
    link       which link (and its company)
    referrer   where the visitor came from: "instagram", "facebook", "google" … from the Referer header or
               an app's in-app browser; the bare host for any other site; "direct" when nothing says
    device     iOS, Android, Windows, macOS, Linux or Other, from the User-Agent
    country    2 letters from our proxy's header (COUNTRY_HEADER), when there is one
    ip_hash    HMAC-SHA256 of the visitor's IP with the server's secret, 32 hex characters. Never the IP
               itself: the same visitor gives the same hash (unique visitors can be counted), but without
               the secret nobody can work back to the address.
    is_bot     link-preview bots (WhatsApp, Slack, Facebook, Instagram's previews …): saved, never counted (FR-R7)

How it reaches Postgres (REDIRECT_MODE):
    postgres   save_now(): one INSERT in the request, before the 302 (Module 2, FR-R5)
    redis      queue(): one XADD to the Redis Stream "clicks:queue", and the worker's save_queued() moves the
               clicks into Postgres in batches (Module 4: "the click insert moves behind a queue")

If saving fails, the visitor still gets the 302 (FR-R6: a lost click is better than a broken link). The
click is logged as lost and counted in "clicks_lost" on /health: students record how often it happens.
"""

import asyncio
import hashlib
import hmac
import re
import socket
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import Request
from redis.exceptions import ResponseError
from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError

import config
from database import db as database
from database.models import Click, Link
from database.redis import redis
from database.tenant import SYSTEM, apply_context
from middleware.logs import get_logger
from services.rate_limit import client_ip

log = get_logger("services.clicks")

QUEUE = "clicks:queue"  # the Redis Stream
GROUP = "savers"  # its consumer group: every worker reads as part of it, so each click goes to one worker
CONSUMER = f"saver-{socket.gethostname()}"
QUEUE_MAX = 1_000_000  # if the worker is down for long, Redis keeps about this many clicks, then drops the oldest
BATCH = 500  # clicks saved per Postgres statement
STUCK_MS = 30_000  # clicks a worker read but never finished are taken over by a worker after 30 seconds

DEVICES = ("iOS", "Android", "Windows", "macOS", "Linux", "Other")
COUNTS = {"lost": 0}  # clicks this API process couldn't save, since it started (shown on /health)


@dataclass(frozen=True)
class Visit:
    """One click, ready to save."""

    link_id: int
    company_id: int
    at: datetime
    referrer: str
    device: str
    country: str | None
    ip_hash: str
    is_bot: bool


def describe(request: Request, link_id: int, company_id: int) -> Visit:
    agent = request.headers.get("user-agent", "")[:500]
    return Visit(
        link_id=link_id,
        company_id=company_id,
        at=datetime.now(timezone.utc),
        referrer=referrer_of(request.headers.get("referer", ""), agent),
        device=device_of(agent),
        country=country_of(request),
        ip_hash=ip_hash(client_ip(request)),
        is_bot=is_bot(agent),
    )


# ---------- Reading the request ----------

# Link-preview bots: they fetch the link to draw the card in a chat. Named one by one, because a plain "bot"
# would also catch real phones (a "Cubot" Android, for one). Instagram's and iMessage's previews come as
# facebookexternalhit; WhatsApp's as "WhatsApp/2.x" (a person tapping a link in WhatsApp uses their browser).
BOTS = re.compile(
    r"facebookexternalhit|facebot|whatsapp/|slackbot|slack-imgproxy|twitterbot|discordbot|telegrambot|"
    r"linkedinbot|pinterestbot|redditbot|skypeuripreview|applebot|googlebot|bingbot|duckduckbot|yandexbot|"
    r"baiduspider|embedly|vkshare|crawler|spider",
    re.IGNORECASE,
)

# A Referer host (or any of its subdomains: l.instagram.com, m.facebook.com, web.whatsapp.com …) → a name.
SITES = {
    "instagram.com": "instagram", "facebook.com": "facebook", "fb.com": "facebook", "whatsapp.com": "whatsapp",
    "wa.me": "whatsapp", "t.co": "x", "twitter.com": "x", "x.com": "x", "linkedin.com": "linkedin",
    "lnkd.in": "linkedin", "youtube.com": "youtube", "youtu.be": "youtube", "t.me": "telegram",
    "telegram.org": "telegram", "reddit.com": "reddit", "pinterest.com": "pinterest", "pin.it": "pinterest",
    "snapchat.com": "snapchat",
}
GOOGLE = re.compile(r"^(?:.+\.)?google\.[a-z.]+$")  # google.com, google.co.in, news.google.com …
# Apps that open links in their own browser often send no Referer, but say who they are in the User-Agent.
IN_APP = (("Instagram", "instagram"), ("FBAN/", "facebook"), ("FBAV/", "facebook"), ("FB_IAB", "facebook"),
          ("LinkedInApp", "linkedin"), ("Snapchat", "snapchat"), (" Line/", "line"))


def is_bot(agent: str) -> bool:
    return bool(BOTS.search(agent))


def device_of(agent: str) -> str:
    """The order matters: an iPhone says "like Mac OS X", and Android says "Linux"."""
    if re.search(r"iPhone|iPad|iPod", agent):
        return "iOS"
    if "Android" in agent:
        return "Android"
    if "Windows" in agent:
        return "Windows"
    if "Macintosh" in agent or "Mac OS X" in agent:
        return "macOS"
    if "Linux" in agent and "CrOS" not in agent:
        return "Linux"
    return "Other"


def referrer_of(referer: str, agent: str) -> str:
    try:
        host = (urlsplit(referer).hostname or "").lower() if referer else ""
    except ValueError:  # a Referer that isn't a URL
        host = ""
    host = host.removeprefix("www.")
    if host:
        for site, name in SITES.items():
            if host == site or host.endswith("." + site):
                return name
        return "google" if GOOGLE.match(host) else host[:100]
    for marker, name in IN_APP:
        if marker in agent:
            return name
    return "direct"


def country_of(request: Request) -> str | None:
    """Only from our own proxy (TRUSTED_PROXIES): from anyone else, the header could say anything.
    Needs uvicorn --no-proxy-headers: otherwise uvicorn has already replaced the address of a proxy on
    127.0.0.1 with the visitor's, and the header is (safely) ignored."""
    if not config.COUNTRY_HEADER or not request.client or request.client.host not in config.TRUSTED_PROXIES:
        return None
    value = request.headers.get(config.COUNTRY_HEADER, "").strip().upper()
    return value if re.fullmatch(r"[A-Z]{2}", value) and value not in ("XX", "T1") else None  # XX unknown, T1 Tor


def ip_hash(address: str) -> str:
    """The IP as an HMAC with the server's secret: an IPv4 address has only 4 billion values, so a plain
    SHA-256 of it could be reversed by trying them all. With the secret mixed in, it can't."""
    return hmac.new(config.JWT_SECRET.encode(), f"click-ip:{address}".encode(), hashlib.sha256).hexdigest()[:32]


# ---------- Saving: straight away, or through the queue ----------


async def record(visit: Visit) -> None:
    """Saves the click the REDIRECT_MODE way. Never raises: the visitor gets their 302 whatever happens here."""
    if config.REDIRECT_MODE == "redis":
        try:
            async with asyncio.timeout(config.REDIS_TIMEOUT_MS / 1000):
                await queue(visit)
            return
        except Exception as exc:  # Redis down or slow: save it the Module 2 way instead
            log.warning("Click queue unavailable (%r): saving link %s's click straight to Postgres", exc, visit.link_id)
    try:
        await save_now(visit)
    except Exception as exc:
        COUNTS["lost"] += 1
        log.error("Click lost for link %s (%d lost since start): %r", visit.link_id, COUNTS["lost"], exc)


async def save_now(visit: Visit) -> None:
    """One INSERT, as "system" inside the link's company (only the system may add clicks: migration 0014)."""
    async with database.engine.begin() as connection:  # read at call time: the tests swap the engine
        await apply_context(connection, visit.company_id, None, SYSTEM)
        await connection.execute(insert(Click).values(**asdict(visit)))


async def queue(visit: Visit) -> None:
    fields = {"link": visit.link_id, "company": visit.company_id, "at": visit.at.isoformat(), "ref": visit.referrer,
              "dev": visit.device, "country": visit.country or "", "ip": visit.ip_hash, "bot": int(visit.is_bot)}
    await redis().xadd(QUEUE, fields, maxlen=QUEUE_MAX, approximate=True)


async def waiting() -> int:
    """Clicks in the queue not saved yet (for /health)."""
    return await redis().xlen(QUEUE)


# ---------- The worker's side: queue → Postgres ----------


async def save_queued() -> int:
    """Moves queued clicks into Postgres, BATCH at a time, until the queue is empty. Returns how many it saved.

    A batch is acknowledged (and deleted from Redis) only after Postgres has it. If the worker stops before
    that, the clicks stay "pending" in the group and are taken over after STUCK_MS: saved at least once.
    Their queue_id is unique in clicks, so a second save of the same click adds nothing: exactly once."""
    r = redis()
    await _ensure_group(r)
    saved = 0
    # 1. Clicks a worker read but never finished (it crashed, or Postgres was down): take them over.
    _next, stuck, *_ = await r.xautoclaim(QUEUE, GROUP, CONSUMER, min_idle_time=STUCK_MS, start_id="0-0", count=BATCH)
    if stuck:
        saved += await _save_batch(r, stuck)
    # 2. New clicks.
    while True:
        answer = await r.xreadgroup(GROUP, CONSUMER, {QUEUE: ">"}, count=BATCH)
        entries = answer[0][1] if answer else []
        if entries:
            saved += await _save_batch(r, entries)
        if len(entries) < BATCH:
            return saved


async def _ensure_group(r) -> None:
    """Creates the consumer group (and the stream) the first time. id "0": read the queue from its start."""
    try:
        await r.xgroup_create(QUEUE, GROUP, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):  # BUSYGROUP: it exists already, which is the usual case
            raise


async def _save_batch(r, entries: list) -> int:
    rows, malformed = [], 0
    for entry_id, fields in entries:
        try:
            rows.append(_row(entry_id, fields))
        except (KeyError, TypeError, ValueError):  # can't be saved, ever: drop it rather than retry forever
            malformed += 1
    if malformed:
        log.warning("Dropped %d malformed click(s) from the queue", malformed)

    by_company: dict[int, list[dict]] = {}
    for row in rows:
        by_company.setdefault(row["company_id"], []).append(row)
    saved = 0
    for company_id, company_rows in by_company.items():
        try:
            saved += await _insert(company_id, company_rows)
        except (IntegrityError, DataError):
            # Postgres refused a row (Postgres being DOWN raises something else, and the batch is tried again
            # later). Save the clicks one by one and drop only the refused one, so it can't block the queue.
            for row in company_rows:
                try:
                    saved += await _insert(company_id, [row])
                except (IntegrityError, DataError) as exc:
                    log.error("Dropped click %s from the queue: Postgres refused it (%r)", row["queue_id"], exc)

    ids = [entry_id for entry_id, _ in entries]
    async with r.pipeline(transaction=True) as pipe:  # saved: done with them
        pipe.xack(QUEUE, GROUP, *ids)
        pipe.xdel(QUEUE, *ids)
        await pipe.execute()
    return saved


async def _insert(company_id: int, rows: list[dict]) -> int:
    """One INSERT for some clicks of one company, as "system" inside it. Skips clicks whose link was erased
    since they were queued (nowhere to put them) and clicks saved before (the same queue_id)."""
    async with database.engine.begin() as connection:
        await apply_context(connection, company_id, None, SYSTEM)
        wanted = list({row["link_id"] for row in rows})
        alive = set(await connection.scalars(select(Link.id).where(Link.id.in_(wanted))))
        rows = [row for row in rows if row["link_id"] in alive]
        if not rows:
            return 0
        statement = pg_insert(Click).values(rows).on_conflict_do_nothing(
            index_elements=["queue_id"], index_where=Click.queue_id.is_not(None)
        )
        return (await connection.execute(statement)).rowcount


def _row(entry_id: str, fields: dict) -> dict:
    """A queue entry as a clicks row, checked so the INSERT can't fail on it."""
    ip, country = fields["ip"], fields.get("country") or None
    if not re.fullmatch(r"[0-9a-f]{32}", ip) or (country is not None and not re.fullmatch(r"[A-Z]{2}", country)):
        raise ValueError("bad ip hash or country")
    return {
        "company_id": int(fields["company"]),
        "link_id": int(fields["link"]),
        "at": datetime.fromisoformat(fields["at"]),
        "referrer": (fields["ref"] or "direct")[:100],
        "device": fields["dev"] if fields["dev"] in DEVICES else "Other",
        "country": country,
        "ip_hash": ip,
        "is_bot": fields["bot"] == "1",
        "queue_id": entry_id,
    }
