"""The `migrate` container's second step, after `alembic upgrade head`: lets snip_app (made by migration 0011)
log in with the password the setup container made. Like database/app_role.py, it sends Postgres only the
SCRAM-SHA-256 hash, so the password itself never reaches the server or its logs. Then it checks, as
snip_app, that row-level security applies. Safe to run on every start.
"""

import asyncio
import os
from pathlib import Path

import asyncpg

from database.app_role import APP_ROLE, scram_sha_256


def plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def main() -> None:
    password = Path("/run/snip/app_password").read_text().strip()
    owner = await asyncpg.connect(plain(os.environ["MIGRATIONS_DATABASE_URL"]))
    try:
        await owner.execute(f"ALTER ROLE {APP_ROLE} LOGIN PASSWORD '{scram_sha_256(password)}'")
    finally:
        await owner.close()

    app = await asyncpg.connect(plain(os.environ["DATABASE_URL"]))
    try:
        bypasses = await app.fetchval("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
    finally:
        await app.close()
    if bypasses:
        raise SystemExit(f"{APP_ROLE} can bypass row-level security: refusing to start")
    print(f"{APP_ROLE} can log in; row-level security applies to it")


if __name__ == "__main__":
    asyncio.run(main())
