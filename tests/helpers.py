"""Small tools the tests share: run SQL, the seeded world, sign someone in, get a code, swap it.

The seeded world (refilled before every test by conftest.py):

    Snip Test Co (sniptest.in)                         Other Co (otherco.in)
      1 Riya Kapoor   admin       XYZ: admin             4 Olga Ortiz  admin   Other: admin
      2 Meera Shah    coordinator XYZ: viewer
      3 Dev Mehta     member      not on XYZ's list
      5 Ina Lal       member      inactive (never activated her invite)

    Project XYZ    (client_id XYZ)    redirects: http://localhost:3002/login/snip
                                                 http://localhost:3002/cb?from=snip
    Project Other  (client_id OTHER)  redirect:  https://other.example.com/cb
"""

import asyncio
import base64
import hashlib
import hmac
import secrets

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import config
import database.db as db
from database.tenant import use_context
from main import app
from services.links import clicks
from services.messaging import kafka

# Every request and every helper below opens its own connection (NullPool), so nothing is shared between
# the app (which TestClient runs on its own event loop) and the helpers (which run on another).
db.engine = create_async_engine(config.DATABASE_URL, poolclass=NullPool)
db.SessionLocal.configure(bind=db.engine)


# The app runs as snip_app, exactly as in real life, so row-level security applies to every test request.
# (It logs in as this run's throwaway member of snip_app (tests/conftest.py); SET ROLE makes it snip_app itself.)
@event.listens_for(db.engine.sync_engine, "connect")
def _as_app_role(dbapi_connection, _record):
    cursor = dbapi_connection.cursor()
    cursor.execute("SET ROLE snip_app")
    cursor.close()


# The helpers below (seeding, checking) run as the owner: they see and change everything, past the policies.
owner_engine = create_async_engine(config.MIGRATIONS_DATABASE_URL, poolclass=NullPool)
OwnerSession = async_sessionmaker(owner_engine, expire_on_commit=False)

ISSUER = config.OAUTH_ISSUER  # http://localhost:3000/api
XYZ = "snip_aaaaaaaaaaaaaaaaaaaaaaaa"
OTHER = "snip_bbbbbbbbbbbbbbbbbbbbbbbb"
XYZ_REDIRECT = "http://localhost:3002/login/snip"
XYZ_REDIRECT_2 = "http://localhost:3002/cb?from=snip"
OTHER_REDIRECT = "https://other.example.com/cb"
XYZ_SECRET = secrets.token_urlsafe(32)  # made up for this run; only its hash goes in the database
OTHER_SECRET = secrets.token_urlsafe(32)
LOGIN_CODE = "123456"  # the emailed 6-digit code, put straight into login_otps
PASSWORD = "Tangerine-Ladder-42"  # set_password() gives people this one


# ---------- SQL ----------
async def _run(statements: list[tuple[str, dict]]):
    async with OwnerSession() as session:
        result = None
        for query, params in statements:
            result = await session.execute(text(query), params)
        rows = result.all() if result is not None and result.returns_rows else []
        await session.commit()
        return rows


def sql(query: str, **params) -> list:
    """Runs one SQL statement on the test database and returns its rows."""
    return asyncio.run(_run([(query, params)]))


def as_app(query: str, company=None, user=None, role=None, **params):
    """Runs one SQL statement as snip_app (the app's role) inside the given context: no app code, just Postgres."""

    async def run():
        async with db.SessionLocal() as session:
            await use_context(session, company, user, role)
            result = await session.execute(text(query), params)
            rows = result.all() if result.returns_rows else result.rowcount
            await session.commit()
            return rows

    return asyncio.run(run())


def one(query: str, **params):
    """The first value of the first row (or None)."""
    rows = sql(query, **params)
    return rows[0][0] if rows else None


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def reset_and_seed() -> None:
    """Empties every table except roles, then puts the world above back."""
    statements = [
        ("TRUNCATE companies, users, sessions, login_otps, magic_links, oauth_clients, oauth_redirect_uris, project_members, "
         "oauth_codes, oauth_consents, rate_limits, workspaces, workspace_members, links, link_events, clicks, link_shares, link_alerts, processed_events, email_log, idempotency_keys, "
         "outbox, notifications, notification_prefs, audit_log, reports, report_schedules RESTART IDENTITY CASCADE", {}),
        ("INSERT INTO companies(tenant_id, name, domain) VALUES "
         "(gen_random_uuid(), 'Snip Test Co', 'sniptest.in'), (gen_random_uuid(), 'Other Co', 'otherco.in')", {}),
        ("INSERT INTO users(company_id, role_id, full_name, email, is_active) VALUES "
         "(1, 1, 'Riya Kapoor', 'riya@sniptest.in', true), "
         "(1, 2, 'Meera Shah', 'meera@sniptest.in', true), "
         "(1, 3, 'Dev Mehta', 'dev@sniptest.in', true), "
         "(2, 1, 'Olga Ortiz', 'olga@otherco.in', true), "
         "(1, 3, 'Ina Lal', 'ina@sniptest.in', false)", {}),
        ("INSERT INTO oauth_clients(company_id, created_by, name, client_id, client_secret_hash) VALUES "
         "(1, 1, 'XYZ', :xyz, :xyz_hash), (2, 4, 'Other', :other, :other_hash)",
         {"xyz": XYZ, "xyz_hash": sha256(XYZ_SECRET), "other": OTHER, "other_hash": sha256(OTHER_SECRET)}),
        ("INSERT INTO oauth_redirect_uris(oauth_client_id, company_id, uri) VALUES (1, 1, :a), (1, 1, :b), (2, 2, :c)",
         {"a": XYZ_REDIRECT, "b": XYZ_REDIRECT_2, "c": OTHER_REDIRECT}),
        ("INSERT INTO project_members(oauth_client_id, user_id, company_id, role) VALUES (1, 1, 1, 'admin'), (1, 2, 1, 'viewer'), (2, 4, 2, 'admin')", {}),
    ]
    asyncio.run(_run(statements))


# ---------- Clicks through Kafka (Phase 16) ----------
# TestClient runs each request on a new event loop, and a Kafka producer belongs to the loop it started on. So
# in tests the redirect can't keep a producer: KAFKA["open"] is False and the click goes to the API's buffer
# (exactly what happens when Kafka is down). drain_clicks() then does the rest for real, in one loop: sends the
# buffer to Kafka, runs the click writer until it has caught up, and closes everything.
# tests/links/test_click_stream.py opens the gate for tests that run the app with a real producer.
KAFKA = {"open": False}
_real_producer = kafka.producer


async def gated_producer():
    return await _real_producer() if KAFKA["open"] else None


def drain_clicks() -> int:
    """The worker's job: buffered clicks → Kafka → Postgres. Returns how many Kafka messages the writer handled."""
    async def run():
        was, KAFKA["open"] = KAFKA["open"], True
        try:
            await clicks.flush_buffer()
            assert not clicks.BUFFER, "Kafka didn't take the buffered clicks"
            writer = clicks.ClickWriter()
            await writer.start()
            try:
                return await writer.drain()
            finally:
                await writer.stop()
        finally:
            KAFKA["open"] = was
            await kafka.close_kafka()

    return asyncio.run(run())


def skip_old_clicks() -> None:
    """Moves the click writer's group to the end of the test topic, so clicks from earlier tests (whose links
    no longer exist, or are other links with the same ids now) are never read in this one."""
    from aiokafka import AIOKafkaConsumer, TopicPartition

    async def run():
        consumer = AIOKafkaConsumer(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS, group_id=kafka.click_writer_group(),
                                    enable_auto_commit=False)
        await consumer.start()
        try:
            partitions = [TopicPartition(kafka.CLICKS.full_name, p) for p in range(kafka.CLICKS.partitions)]
            consumer.assign(partitions)
            ends = await consumer.end_offsets(partitions)
            await consumer.commit({tp: ends[tp] for tp in partitions})
        finally:
            await consumer.stop()

    asyncio.run(kafka.declare_topics())
    asyncio.run(run())


# ---------- Emails through RabbitMQ (Phase 17) ----------
# Like the clicks: TestClient's new event loop per request can't keep a RabbitMQ connection, so in tests the API's
# emails go to this list instead (the autouse fixture in conftest.py). Each entry: (event, priority).
# (Not the outbox TABLE of Phase 20: emails never go through that; see outbox_events() below.)
# tests/notify/test_emails.py sends them to the real RabbitMQ (deliver_outbox) and runs the real email worker.
OUTBOX: list = []


async def outbox_publish(event, priority: int) -> None:
    OUTBOX.append((event, priority))


def deliver_outbox() -> int:
    """Publishes what the API queued to the test vhost's email.send, as the API would have. Returns how many."""
    from services.messaging import rabbit
    from services.notify import mailer

    async def run():
        try:
            for event, priority in OUTBOX:
                await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key=mailer.EMAIL_QUEUE.name, priority=priority)
        finally:
            await rabbit.close_rabbit()

    count = len(OUTBOX)
    asyncio.run(run())
    OUTBOX.clear()
    return count


# Phase 20: what the API saves in the outbox (events, and Phase 19's delayed jobs) stays there in the tests: no
# relay runs. These read it back. test_delayed_jobs.py and test_notifications.py send rows on to the test vhost
# themselves (outbox.relay_once()) when they need RabbitMQ.
def outbox_events(type_: str | None = None, *, unsent_only: bool = False) -> list:
    """The events the API saved in the outbox, oldest first (of one type if given), as Event objects."""
    from services.messaging.events import Event

    rows = sql("SELECT event_id, type, company_id, created_at, payload FROM outbox "
               "WHERE (CAST(:type AS text) IS NULL OR type = :type) AND (NOT :unsent OR published_at IS NULL) ORDER BY id",
               type=type_, unsent=unsent_only)
    return [Event(event_id=r[0], type=r[1], company_id=r[2], occurred_at=r[3], payload=r[4]) for r in rows]


def later(type_: str) -> list:
    """The delayed jobs of this type the API saved so far: [(event, routing key on snip.delay, wait or None), ...]."""
    from datetime import timedelta

    keys = sql("SELECT routing_key, delay_ms FROM outbox WHERE type = :type ORDER BY id", type=type_)
    return [(event, key, timedelta(milliseconds=ms) if ms is not None else None)
            for event, (key, ms) in zip(outbox_events(type_), keys)]


# ---------- People ----------
def api() -> TestClient:
    """A fresh 'browser' talking to the app: its own cookie jar."""
    return TestClient(app)


def new_session(user_id: int, signed_in_with: str = "password", **columns) -> str:
    """Saves a session row for this person, as a sign-in would, and returns the cookie's secret.
    Extra columns (expires_at=..., last_seen_at=...) are SQL expressions, e.g. "now() - interval '1 hour'"."""
    secret = secrets.token_urlsafe(32)
    values = {"expires_at": "now() + interval '12 hours'", "last_seen_at": "now()", **columns}
    sql(f"INSERT INTO sessions(user_id, company_id, token_hash, signed_in_with, expires_at, last_seen_at) "
        f"VALUES (:id, (SELECT company_id FROM users WHERE id = :id), :h, :m, {values['expires_at']}, {values['last_seen_at']})",
        id=user_id, h=sha256(secret), m=signed_in_with)
    return secret


def csrf_for(secret: str) -> str:
    """The snip_csrf value Snip would have set next to this session (services/auth/sessions.py)."""
    return hmac.new(config.JWT_SECRET.encode(), f"csrf:{secret}".encode(), hashlib.sha256).hexdigest()


def as_user(user_id: int) -> dict:
    """Headers for one request as this person: their session cookie, and the CSRF header a Snip page adds."""
    secret = new_session(user_id)
    return {"Cookie": f"snip_session={secret}", "X-CSRF-Token": csrf_for(secret)}


def set_password(user_id: int, password: str = PASSWORD) -> None:
    from middleware.auth import hash_password

    sql("UPDATE users SET password_hash = :h WHERE id = :id", h=asyncio.run(hash_password(password)), id=user_id)


def put_login_code(user_id: int, code: str = LOGIN_CODE, purpose: str = "second_step") -> None:
    """As if Snip had just emailed this user a code for this purpose (saved as an HMAC, like services/auth/otp.py)."""
    code_hash = hmac.new(config.JWT_SECRET.encode(), code.encode(), hashlib.sha256).hexdigest()
    asyncio.run(_run([
        ("DELETE FROM login_otps WHERE user_id = :id AND purpose = :p", {"id": user_id, "p": purpose}),
        ("INSERT INTO login_otps(user_id, company_id, purpose, code_hash, attempts, created_at, expires_at) "
         "VALUES (:id, (SELECT company_id FROM users WHERE id = :id), :p, :h, 0, now(), now() + interval '10 minutes')",
         {"id": user_id, "p": purpose, "h": code_hash}),
    ]))


def signed_in(email: str) -> TestClient:
    """A browser signed in to Snip: it holds the snip_session cookie, and sends X-CSRF-Token like Snip's pages do."""
    browser = api()
    secret = new_session(one("SELECT id FROM users WHERE email = :e", e=email))
    browser.cookies.set("snip_session", secret)
    browser.headers["X-CSRF-Token"] = csrf_for(secret)
    return browser


# ---------- Login with Snip, the app's half ----------
def pkce() -> tuple[str, str]:
    """A PKCE verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_request(client_id=XYZ, redirect_uri=XYZ_REDIRECT, scope="openid email profile", state="state-1", nonce="nonce-1"):
    """What an app puts in the link to Snip's authorize page. Returns (the parameters, the verifier it keeps)."""
    verifier, challenge = pkce()
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": scope,
              "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
    return params, verifier


def get_code(browser: TestClient, **request) -> tuple[str, str]:
    """Signed-in browser clicks Allow. Returns (the one-time code, the app's verifier)."""
    from urllib.parse import parse_qs, urlsplit

    params, verifier = authorize_request(**request)
    response = browser.post("/oauth/authorize", json={**params, "approve": True})
    assert response.status_code == 200, response.text
    return parse_qs(urlsplit(response.json()["redirect"]).query)["code"][0], verifier


def swap(code: str, verifier: str, client_id=XYZ, secret=XYZ_SECRET, redirect_uri=XYZ_REDIRECT, **extra):
    """The app's server swaps the code at the token endpoint (form-encoded, client_secret_post)."""
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "client_id": client_id,
            "client_secret": secret, "code_verifier": verifier, **extra}
    return api().post("/oauth/token", data=form)


def snip_public_key():
    """Snip's public key, read from its JWKS, as an app would."""
    return jwt.PyJWK(api().get("/.well-known/jwks.json").json()["keys"][0]).key
