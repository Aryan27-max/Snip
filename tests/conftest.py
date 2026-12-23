"""Setup shared by every test. pytest loads this file first, by itself.

Each test run gets its OWN throwaway database, snip_test_<random>: it is made at the start, migrated with
Alembic, and dropped at the end. The app logs in to it as a throwaway login of the same name, a plain member
of snip_app (row-level security applies, and it can't become anyone more powerful); it is dropped too. The tests also get their own JWT_SECRET and signing key, and email
goes nowhere. Your real database (the one DATABASE_URL names), your Mailpit and keys/snip_signing_key.pem are never touched.
Redis: the tests use database 15 of your local Redis (the app uses 0) and empty only that one.

Before EVERY test the tables are emptied and refilled with the same small world (see seed() below),
so each test starts clean and the tests can run in any order.

Needs: Postgres running, and the user in DATABASE_URL allowed to create databases (true for a local brew Postgres).
How it all works, the helpers, and the e2e and XYZ tests: docs/agent/testing.md.
"""

import asyncio
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from dotenv import dotenv_values
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent

# ---------- 1. Settings for the test run (set BEFORE any app code reads config.py) ----------
# config.py's load_dotenv() never overrides a variable that's already set, so these win over .env.
# The owner's account (it can create databases; snip_app can't). MIGRATIONS_DATABASE_URL if set, else DATABASE_URL.
_env = dotenv_values(ROOT / ".env")
_real_url = make_url(
    os.environ.get("MIGRATIONS_DATABASE_URL") or _env.get("MIGRATIONS_DATABASE_URL")
    or os.environ.get("DATABASE_URL") or _env.get("DATABASE_URL") or "postgresql+asyncpg://localhost/postgres"
)
TEST_DB = f"snip_test_{secrets.token_hex(4)}"
TEST_LOGIN = TEST_DB  # the app's login for this run (see the docstring); its password is made up here
_TEST_LOGIN_PASSWORD = secrets.token_urlsafe(24)
# Same Redis server and password as the app, but database 15, which the tests may wipe.
TEST_REDIS_DB = 15
_real_redis = os.environ.get("REDIS_URL") or dotenv_values(ROOT / ".env").get("REDIS_URL") or "redis://127.0.0.1:6379/0"
TEST_REDIS_URL = urlsplit(_real_redis)._replace(path=f"/{TEST_REDIS_DB}").geturl()
KEY_DIR = tempfile.mkdtemp(prefix="snip-test-keys-")
REPORTS_DIR = tempfile.mkdtemp(prefix="snip-test-reports-")  # the report files the tests build (Phase 21)
# Same RabbitMQ server and user as the app, but the vhost "snip_test": the tests' queues never mix with the real
# ones (made with the snip user: docs/agent/testing.md, "What the backend tests need"). Kafka: same broker, every
# topic name starts with "snip-test-".
_real_rabbit = os.environ.get("RABBITMQ_URL") or _env.get("RABBITMQ_URL") or "amqp://127.0.0.1:5672/snip"
TEST_RABBITMQ_URL = urlsplit(_real_rabbit)._replace(path="/snip_test").geturl()
TEST_KAFKA_PREFIX = "snip-test-"

os.environ.update(
    {
        "DATABASE_URL": _real_url.set(database=TEST_DB, username=TEST_LOGIN, password=_TEST_LOGIN_PASSWORD).render_as_string(hide_password=False),
        "MIGRATIONS_DATABASE_URL": _real_url.set(database=TEST_DB).render_as_string(hide_password=False),
        "JWT_SECRET": secrets.token_urlsafe(32),  # made up for this run
        "BCRYPT_ROUNDS": "4",  # fast hashing: we're not protecting anything here
        "APP_BASE_URL": "http://localhost:3000",
        "OAUTH_ISSUER": "http://localhost:3000/api",
        "OAUTH_SIGNING_KEY_FILE": f"{KEY_DIR}/signing_key.pem",  # a fresh key, made on first use
        "SMTP_HOST": "127.0.0.1",
        "SMTP_PORT": "9",  # nothing listens there: no test email can reach a real inbox
        "GOOGLE_CLIENT_ID": "",
        "GOOGLE_CLIENT_SECRET": "",
        "REDIS_URL": TEST_REDIS_URL,
        "RATE_LIMIT_TIMEOUT_MS": "2000",  # a first connection in a test can be slow; failures are tested on purpose
        "REDIS_TIMEOUT_MS": "2000",  # the same for the redirect's cache
        "KAFKA_SEND_TIMEOUT_MS": "5000",  # a click send in a test may be the loop's first
        "REDIRECT_MODE": "redis",  # the default; test_redirects.py runs every test in both modes
        "SHORT_LINK_BASE_URL": "http://localhost:8000",
        "RABBITMQ_URL": TEST_RABBITMQ_URL,
        "KAFKA_BOOTSTRAP_SERVERS": os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or _env.get("KAFKA_BOOTSTRAP_SERVERS") or "127.0.0.1:9092",
        "KAFKA_TOPIC_PREFIX": TEST_KAFKA_PREFIX,
        "TRASH_ERASE_SECONDS": "2",  # AC22: "short TTL in test config" (the real one is 30 days)
        "REPORTS_DIR": REPORTS_DIR,
        "OPS_COMPANY_DOMAIN": "",  # Phase 22: nobody runs Snip unless a test says so (tests/admin/test_system_health.py)
    }
)


# ---------- 2. Make the database at the start, drop it at the end ----------
async def _as_admin(statement: str) -> None:
    """Runs CREATE / DROP DATABASE from the server's 'postgres' database (you can't drop the one you're in)."""
    import asyncpg

    dsn = _real_url.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False)
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute(statement)
    finally:
        await connection.close()


def _test_redis():
    """A plain (not async) client for the test database 15, for set-up and checks."""
    import redis

    client = redis.Redis.from_url(TEST_REDIS_URL, socket_timeout=2)
    assert client.connection_pool.connection_kwargs.get("db") == TEST_REDIS_DB  # never wipe the app's data
    return client


def _brokers_or_exit() -> None:
    """RabbitMQ and Kafka must be up (Phase 15): the messaging tests use them, and /health reports them."""
    from services.messaging.kafka import kafka_ok
    from services.messaging.rabbit import close_rabbit, rabbit_ok

    async def check():
        try:
            return await rabbit_ok(), await kafka_ok()
        finally:
            await close_rabbit()

    rabbit, kafka = asyncio.run(check())
    down = [name for name, up in (("rabbitmq", rabbit), ("kafka", kafka)) if not up]
    if down:
        pytest.exit(f"{' and '.join(down)} not reachable for the tests. Start: brew services start {' '.join(down)} "
                    f"(RabbitMQ also needs the vhost snip_test: see docs/agent/testing.md)", returncode=1)


def pytest_sessionstart(session):
    try:
        _test_redis().ping()
    except Exception as exc:
        pytest.exit(f"Redis isn't reachable for the tests ({type(exc).__name__}). Start it: brew services start redis", returncode=1)
    _brokers_or_exit()
    asyncio.run(_as_admin(f'CREATE DATABASE "{TEST_DB}"'))
    done = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=os.environ, capture_output=True, text=True)
    if done.returncode != 0:
        pytest_sessionfinish(session, 1)  # pytest.exit skips the clean-up: do it now
        pytest.exit(f"Alembic couldn't migrate the test database:\n{done.stderr}", returncode=1)
    from database.app_role import scram_sha_256  # only the password's hash is sent to Postgres

    asyncio.run(_as_admin(
        f"CREATE ROLE {TEST_LOGIN} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE "
        f"PASSWORD '{scram_sha_256(_TEST_LOGIN_PASSWORD)}' IN ROLE snip_app"
    ))


def pytest_sessionfinish(session, exitstatus):
    asyncio.run(_as_admin(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)'))
    asyncio.run(_as_admin(f"DROP ROLE IF EXISTS {TEST_LOGIN}"))
    shutil.rmtree(KEY_DIR, ignore_errors=True)
    shutil.rmtree(REPORTS_DIR, ignore_errors=True)


# ---------- 3. A clean, known world before every test ----------
@pytest.fixture(autouse=True)
def fresh_data():
    import helpers

    helpers.reset_and_seed()
    _test_redis().flushdb()  # empties database 15 only
    yield


@pytest.fixture(autouse=True)
def clicks_go_to_the_buffer(monkeypatch):
    """Phase 16: in tests the redirect's clicks wait in the API's buffer until drain_clicks() (helpers.py says why)."""
    import helpers
    from services.links import clicks
    from services.messaging import kafka

    clicks.BUFFER.clear()
    monkeypatch.setitem(clicks.COUNTS, "lost", 0)
    monkeypatch.setitem(helpers.KAFKA, "open", False)
    monkeypatch.setattr(kafka, "producer", helpers.gated_producer)
    yield
    clicks.BUFFER.clear()


@pytest.fixture(autouse=True)
def emails_go_to_the_outbox(monkeypatch):
    """Phase 17: in tests the API's emails wait in helpers.OUTBOX instead of RabbitMQ (helpers.py says why)."""
    import helpers
    from services.messaging import rabbit
    from services.notify import mailer

    helpers.OUTBOX.clear()
    monkeypatch.setattr(mailer, "_publish", helpers.outbox_publish)
    monkeypatch.setattr(rabbit, "_down_until", 0.0)
    yield
    helpers.OUTBOX.clear()
