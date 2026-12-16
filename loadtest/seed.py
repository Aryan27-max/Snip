"""Seeds the throwaway snip_load database for the load test: one workspace with 1,000 links,
load-0001 … load-1000, all pointing at https://example.com/<n>. Run through loadtest/env.py:

    python loadtest/env.py .venv/bin/python loadtest/seed.py

It uses company 1 and its first active coordinator or member as the owner. Run it once after copying the database.
"""

import asyncio

import asyncpg

from monitor import _dsn


async def main() -> None:
    conn = await asyncpg.connect(_dsn())
    try:
        owner = await conn.fetchval(
            "SELECT u.id FROM users u JOIN roles r ON r.id = u.role_id WHERE u.company_id = 1 AND u.is_active "
            "AND r.name IN ('coordinator', 'member') ORDER BY u.id LIMIT 1")
        assert owner, "company 1 needs an active coordinator or member to own the links"
        workspace = await conn.fetchval(
            "INSERT INTO workspaces(company_id, name, created_by) VALUES (1, 'Load test', $1) RETURNING id", owner)
        await conn.execute(
            "INSERT INTO links(company_id, workspace_id, owner_id, code, destination, title) "
            "SELECT 1, $1, $2, 'load-' || lpad(n::text, 4, '0'), 'https://example.com/' || n, 'Load test ' || n "
            "FROM generate_series(1, 1000) n", workspace, owner)
        print(f"seeded workspace {workspace} with {await conn.fetchval('SELECT count(*) FROM links WHERE workspace_id = $1', workspace)} links")
    finally:
        await conn.close()


asyncio.run(main())
