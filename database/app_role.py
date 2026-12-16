"""Gives the app's database role (snip_app, made by migration 0011) a password, and points .env at it.

    python -m database.app_role

Run it once after `alembic upgrade head`; run it again any time to change the password.

What it does:
  1. Makes a random password and sends Postgres only its SCRAM-SHA-256 hash, so the password itself never
     reaches the server or its logs.
  2. Copies .env to backups/ (git-ignored), then rewrites two lines:
        DATABASE_URL            → the same database, as snip_app      (what the API and worker use)
        MIGRATIONS_DATABASE_URL → the owner account you had before    (what Alembic and pg_dump use)
  3. Connects as snip_app and checks row-level security applies to it.
The password is never printed.
"""

import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import shutil
import sys
from datetime import datetime
from pathlib import Path

import asyncpg
from sqlalchemy.engine import make_url

import config

APP_ROLE = "snip_app"
ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"


def scram_sha_256(password: str, iterations: int = 4096) -> str:
    """The hash Postgres stores for a password (RFC 5802/7677), made here so the password stays here."""
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.digest(salted, b"Client Key", "sha256")
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.digest(salted, b"Server Key", "sha256")
    b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def plain(url) -> str:
    """asyncpg wants postgresql://, not SQLAlchemy's postgresql+asyncpg://."""
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def set_line(text: str, key: str, value: str, after: str | None = None) -> str:
    line = f"{key}={value}"
    pattern = re.compile(rf"^{key}=.*$", re.M)
    if pattern.search(text):
        return pattern.sub(lambda _: line, text, count=1)
    anchor = re.search(rf"^{after}=.*$", text, re.M) if after else None
    if anchor:
        return text[: anchor.end()] + "\n" + line + text[anchor.end():]
    return text.rstrip("\n") + "\n" + line + "\n"


async def main() -> None:
    owner = make_url(config.MIGRATIONS_DATABASE_URL)
    if owner.username == APP_ROLE:
        sys.exit("MIGRATIONS_DATABASE_URL must be the tables' owner, not snip_app. Set it in .env and run again.")

    connection = await asyncpg.connect(plain(owner))
    try:
        if not await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", APP_ROLE):
            sys.exit("There's no snip_app role yet. Run `alembic upgrade head` first.")
        password = secrets.token_urlsafe(32)  # letters, digits, - and _ only: safe in a URL and in SQL quotes
        await connection.execute(f"ALTER ROLE {APP_ROLE} LOGIN PASSWORD '{scram_sha_256(password)}'")
    finally:
        await connection.close()

    app = owner.set(username=APP_ROLE, password=password)
    check = await asyncpg.connect(plain(app))
    try:
        who = await check.fetchrow("SELECT current_user AS name, rolsuper OR rolbypassrls AS bypasses FROM pg_roles WHERE rolname = current_user")
    finally:
        await check.close()
    if who["bypasses"]:
        sys.exit("snip_app can bypass row-level security; something is wrong with the role. .env was not changed.")

    backup = ROOT / "backups" / f"env-before-app-role-{datetime.now():%Y%m%d-%H%M%S}"
    backup.parent.mkdir(exist_ok=True)
    shutil.copy2(ENV_FILE, backup)
    backup.chmod(0o600)
    text = ENV_FILE.read_text()
    text = set_line(text, "DATABASE_URL", app.render_as_string(hide_password=False))
    text = set_line(text, "MIGRATIONS_DATABASE_URL", owner.render_as_string(hide_password=False), after="DATABASE_URL")
    ENV_FILE.write_text(text)
    print(f"snip_app has a new password. .env now connects the app as {who['name']} (row-level security on);")
    print(f"migrations keep using {owner.username}. The old .env is in {backup.relative_to(ROOT)}.")
    print("Restart the API and the worker to use it.")


if __name__ == "__main__":
    asyncio.run(main())
