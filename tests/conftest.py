"""Setup shared by every test. pytest loads this file first, by itself.

Each test run gets its OWN throwaway database, snip_test_<random>: it is made at the start, migrated with
Alembic, and dropped at the end. The tests also get their own JWT_SECRET and signing key, and email
goes nowhere. Your real database (alpha_auth), your Mailpit and keys/snip_signing_key.pem are never touched.

Before EVERY test the tables are emptied and refilled with the same small world (see seed() below),
so each test starts clean and the tests can run in any order.

Needs: Postgres running, and the user in DATABASE_URL allowed to create databases (true for a local brew Postgres).
"""

import asyncio
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from dotenv import dotenv_values
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent

# ---------- 1. Settings for the test run (set BEFORE any app code reads config.py) ----------
# config.py's load_dotenv() never overrides a variable that's already set, so these win over .env.
_real_url = make_url(os.environ.get("DATABASE_URL") or dotenv_values(ROOT / ".env").get("DATABASE_URL") or "postgresql+asyncpg://localhost/postgres")
TEST_DB = f"snip_test_{secrets.token_hex(4)}"
KEY_DIR = tempfile.mkdtemp(prefix="snip-test-keys-")

os.environ.update(
    {
        "DATABASE_URL": _real_url.set(database=TEST_DB).render_as_string(hide_password=False),
        "JWT_SECRET": secrets.token_urlsafe(32),  # made up for this run
        "BCRYPT_ROUNDS": "4",  # fast hashing: we're not protecting anything here
        "APP_BASE_URL": "http://localhost:3000",
        "OAUTH_ISSUER": "http://localhost:3000/api",
        "OAUTH_SIGNING_KEY_FILE": f"{KEY_DIR}/signing_key.pem",  # a fresh key, made on first use
        "SMTP_HOST": "127.0.0.1",
        "SMTP_PORT": "9",  # nothing listens there: no test email can reach a real inbox
        "GOOGLE_CLIENT_ID": "",
        "GOOGLE_CLIENT_SECRET": "",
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


def pytest_sessionstart(session):
    asyncio.run(_as_admin(f'CREATE DATABASE "{TEST_DB}"'))
    done = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=os.environ, capture_output=True, text=True)
    if done.returncode != 0:
        pytest.exit(f"Alembic couldn't migrate the test database:\n{done.stderr}", returncode=1)


def pytest_sessionfinish(session, exitstatus):
    asyncio.run(_as_admin(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)'))
    shutil.rmtree(KEY_DIR, ignore_errors=True)


# ---------- 3. A clean, known world before every test ----------
@pytest.fixture(autouse=True)
def fresh_data():
    import helpers

    helpers.reset_and_seed()
    yield
