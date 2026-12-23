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
    redis      send(): the click becomes a "click.recorded" event (services/messaging/events.py) and goes to the Kafka
               topic "clicks", keyed by link id. The redirect waits for Kafka's confirmation (acks=all, at most
               KAFKA_SEND_TIMEOUT_MS), then answers; it never waits for Postgres (PRD FR-MQ3).
               The click writer in the worker (ClickWriter) reads the topic in batches of up to 200, saves each
               batch with one INSERT per company, commits, and only THEN tells Kafka how far it got (FR-MQ5).

If Kafka is down or slow, the click goes into this API process's buffer (up to CLICK_BUFFER_SIZE, 20,000), and
flush_buffer() sends it again every second until Kafka is back (FR-MQ4). If the buffer is full, the click is
dropped, logged and counted in "clicks_lost" on /health: the visitor still gets the 302 (FR-R6). When Kafka
counts as down, and how it's found to be back: services/messaging/kafka.py, "is Kafka down?".

Exactly one row per click (AC9, AC15, AC16): every click has an event_id (a ULID) made once in the redirect.
clicks.event_id is unique and the writer inserts with ON CONFLICT DO NOTHING, so a click read twice (the writer
crashed after saving but before committing its place, a timed-out send that got through anyway and was sent
again from the buffer, a replay of the topic) is saved once.
"""

import asyncio
import hashlib
import hmac
import re
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

from aiokafka import AIOKafkaConsumer
from fastapi import Request
from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError

import config
from database import db as database
from database.models import Click, Link
from database.tenant import SYSTEM, apply_context
from middleware.logs import get_logger
from services.messaging import kafka
from services.messaging.events import BadEvent, Event, new_event
from services.rate_limit import client_ip

log = get_logger("services.links.clicks")

EVENT_TYPE = "click.recorded"
DEVICES = ("iOS", "Android", "Windows", "macOS", "Linux", "Other")
COUNTS = {"lost": 0}  # clicks this API process couldn't save, since it started (shown on /health)
# Clicks Kafka couldn't take yet, oldest first (this API process only; FR-MQ4). Bounded: see keep().
BUFFER: deque[Event] = deque()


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


# ---------- Saving: straight away (postgres mode), or through Kafka (redis mode) ----------


async def record(visit: Visit) -> None:
    """Saves the click the REDIRECT_MODE way. Never raises: the visitor gets their 302 whatever happens here."""
    if config.REDIRECT_MODE == "redis":
        event = to_event(visit)
        if not await send(event):
            keep(event)
        return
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


def to_event(visit: Visit) -> Event:
    """The click as a "click.recorded" event: the envelope carries the company and the time, the payload the rest.
    Never the visitor's address: only its hash."""
    event = new_event(EVENT_TYPE, visit.company_id, {
        "link_id": visit.link_id, "referrer": visit.referrer, "device": visit.device,
        "country": visit.country, "ip_hash": visit.ip_hash, "is_bot": visit.is_bot,
    })
    return event.model_copy(update={"occurred_at": visit.at})


async def send(event: Event, resend: bool = False) -> bool:
    """Sends one click to Kafka and waits for its confirmation (at most KAFKA_SEND_TIMEOUT_MS). True if Kafka has
    it. False if Kafka is down, slow or marked down (then the caller keeps it in the buffer).

    resend=True is the buffer's resend (flush_buffer), never a visitor's redirect: it tries Kafka even while it's
    marked down, because that's how we find out Kafka is back. Redirects keep skipping it meanwhile."""
    if kafka.is_marked_down() and not resend:
        return False
    producer = await kafka.producer()
    if producer is None:
        if resend:
            kafka.mark_down()  # still no producer (Kafka unreachable): redirects keep skipping it
        return False
    try:
        async with asyncio.timeout(config.KAFKA_SEND_TIMEOUT_MS / 1000):
            await producer.send_and_wait(kafka.CLICKS.full_name, event.to_bytes(),
                                         key=str(event.payload["link_id"]).encode())  # one link's clicks stay in order
    except Exception as exc:
        # A send that timed out may still arrive; sent again from the buffer, it's saved once (event_id).
        if isinstance(exc, kafka.SLOW) and not kafka.is_marked_down():
            kafka.send_was_slow()  # Kafka may be fine: down only after a few slow sends in a row
        else:
            kafka.mark_down()  # Kafka said no, or a resend found it still down: redirects keep skipping it
        if isinstance(exc, kafka.BROKEN):
            kafka.replace_producer()  # this producer can never send again (kafka.BROKEN says why)
        log.warning("Kafka didn't take a click (%s); buffering it", type(exc).__name__)
        return False
    kafka.send_worked()
    return True


def keep(event: Event) -> None:
    """Puts a click in the buffer, or counts it as lost when the buffer is full (FR-MQ4)."""
    if len(BUFFER) >= config.CLICK_BUFFER_SIZE:
        COUNTS["lost"] += 1
        log.error("Click buffer full (%d): click for link %s lost (%d lost since start)",
                  len(BUFFER), event.payload.get("link_id"), COUNTS["lost"])
        return
    BUFFER.append(event)


async def flush_buffer() -> int:
    """Sends buffered clicks to Kafka, oldest first, until the buffer is empty or Kafka fails again. Returns how
    many it sent. The API runs it every second (main.py); it tries Kafka even while redirects are skipping it, and
    only a send that gets through lets them back (kafka.py, "is Kafka down?")."""
    sent = 0
    while BUFFER:
        event = BUFFER[0]
        if not await send(event, resend=True):
            break
        BUFFER.popleft()
        sent += 1
    if sent:
        log.info("Sent %d buffered click(s) to Kafka (%d still buffered)", sent, len(BUFFER))
    return sent


async def keep_flushing(stop: asyncio.Event) -> None:
    """The API's background task: flush the buffer every second until the API stops."""
    while not stop.is_set():
        try:
            if BUFFER:
                await flush_buffer()
        except Exception:
            log.exception("Flushing the click buffer failed; trying again in a second")
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass


async def waiting() -> int | None:
    """Clicks on Kafka not saved yet: the click writer's lag (for /health). None if Kafka can't be asked."""
    return await kafka.lag(kafka.click_writer_group(), kafka.CLICKS.full_name)


# ---------- The worker's side: Kafka → Postgres ----------


class ClickWriter:
    """Reads clicks from Kafka and saves them in Postgres, a batch at a time (PRD FR-MQ5).

        writer = ClickWriter(); await writer.start()
        await writer.run_once()        # one batch: read up to 200, INSERT, COMMIT, then commit the offsets
        await writer.stop()

    The order is what makes it safe. Kafka's committed offset ("how far the group got") moves only after Postgres
    has committed the batch. If the worker dies in between (kill -9), the next writer starts from the old offset
    and reads those clicks again; their event_ids are already in clicks, so nothing is added twice (AC15).
    Several workers can run at once: Kafka gives each one its own partitions (FR-ID3)."""

    def __init__(self) -> None:
        self.consumer = AIOKafkaConsumer(
            kafka.CLICKS.full_name,
            bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS,
            group_id=kafka.click_writer_group(),
            client_id="snip-click-writer",
            enable_auto_commit=False,  # we commit, after Postgres does
            auto_offset_reset="earliest",  # a brand-new group starts at the oldest click, not the newest
            max_poll_records=config.CLICK_BATCH,
        )

    async def start(self) -> None:
        await asyncio.wait_for(self.consumer.start(), timeout=config.BROKER_TIMEOUT_SECONDS)

    async def stop(self) -> None:
        await self.consumer.stop()

    async def run_once(self, wait_ms: int = 1000) -> int:
        """Reads one batch (waiting up to wait_ms for clicks), saves it, commits its offsets. Returns how many
        messages it handled. If saving fails (Postgres down), goes back to the last committed offsets, so the
        same clicks are read again next time, and raises."""
        batches = await self.consumer.getmany(timeout_ms=wait_ms, max_records=config.CLICK_BATCH)
        records = [record for batch in batches.values() for record in batch]
        if not records:
            return 0
        try:
            await save_events(records)
        except Exception:
            for partition in batches:
                await self.consumer.seek_to_committed(partition)
            raise
        await self.consumer.commit()  # only now: Postgres has the batch
        return len(records)

    async def caught_up(self) -> bool:
        """True when this writer has read everything in its partitions (for tests and drills)."""
        partitions = list(self.consumer.assignment())
        if not partitions:
            return False
        ends = await self.consumer.end_offsets(partitions)
        for tp in partitions:
            if await self.consumer.position(tp) < ends[tp]:
                return False
        return True

    async def drain(self, wait_ms: int = 200) -> int:
        """Runs batches until caught up; returns how many messages it handled (for tests and drills)."""
        handled = 0
        while True:
            count = await self.run_once(wait_ms)
            handled += count
            if count == 0 and await self.caught_up():
                return handled


async def save_events(records: list) -> int:
    """Saves a batch of Kafka records as click rows: one INSERT per company, as "system" inside it. Returns how
    many rows were added. Messages that can never be saved (not a click event, bad fields) are logged and skipped,
    so one broken message can't block the topic."""
    rows, broken = [], 0
    for record in records:
        try:
            rows.append(_row(Event.from_bytes(record.value)))
        except (BadEvent, KeyError, TypeError, ValueError):
            broken += 1
    if broken:
        log.warning("Skipped %d click message(s) that can't be saved", broken)

    by_company: dict[int, list[dict]] = {}
    for row in rows:
        by_company.setdefault(row["company_id"], []).append(row)
    saved = 0
    for company_id, company_rows in by_company.items():
        try:
            saved += await _insert(company_id, company_rows)
        except (IntegrityError, DataError):
            # Postgres refused a row (Postgres being DOWN raises something else, and the batch is read again
            # later). Save the clicks one by one and drop only the refused one, so it can't block the topic.
            for row in company_rows:
                try:
                    saved += await _insert(company_id, [row])
                except (IntegrityError, DataError) as exc:
                    log.error("Dropped click %s: Postgres refused it (%r)", row["event_id"], exc)
    return saved


async def _insert(company_id: int, rows: list[dict]) -> int:
    """One INSERT for some clicks of one company, as "system" inside it. Skips clicks whose link was erased
    since they were sent (nowhere to put them) and clicks saved before (the same event_id)."""
    async with database.engine.begin() as connection:
        await apply_context(connection, company_id, None, SYSTEM)
        wanted = list({row["link_id"] for row in rows})
        alive = set(await connection.scalars(select(Link.id).where(Link.id.in_(wanted))))
        rows = [row for row in rows if row["link_id"] in alive]
        if not rows:
            return 0
        statement = pg_insert(Click).values(rows).on_conflict_do_nothing(
            index_elements=["event_id"], index_where=Click.event_id.is_not(None)
        )
        return (await connection.execute(statement)).rowcount


def _row(event: Event) -> dict:
    """A click.recorded event as a clicks row, checked so the INSERT can't fail on it."""
    if event.type != EVENT_TYPE:
        raise ValueError(f"not a click: {event.type}")
    data = event.payload
    ip, country = data["ip_hash"], data.get("country") or None
    if not re.fullmatch(r"[0-9a-f]{32}", ip) or (country is not None and not re.fullmatch(r"[A-Z]{2}", country)):
        raise ValueError("bad ip hash or country")
    return {
        "company_id": event.company_id,
        "link_id": int(data["link_id"]),
        "at": event.occurred_at,
        "referrer": (data.get("referrer") or "direct")[:100],
        "device": data.get("device") if data.get("device") in DEVICES else "Other",
        "country": country,
        "ip_hash": ip,
        "is_bot": bool(data.get("is_bot")),
        "event_id": event.event_id,
    }
