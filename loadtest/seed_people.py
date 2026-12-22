"""Seeds the people of the throwaway snip_load database for the Module 4 lab (python loadtest/lab.py db): one
company, Snip Test Co (sniptest.in), with Riya (admin), Meera (coordinator; seed.py makes her the owner of the
1,000 links) and Dev (member). Made up, like the tests' world: nobody real, no passwords. Run through env.py:

    python loadtest/env.py .venv/bin/python loadtest/seed_people.py
"""

import asyncio

import asyncpg

from lab import PEOPLE
from monitor import _dsn


async def main() -> None:
    conn = await asyncpg.connect(_dsn())  # the owner, on snip_load only (_dsn checks)
    try:
        company = await conn.fetchval(
            "INSERT INTO companies(tenant_id, name, domain) VALUES (gen_random_uuid(), 'Snip Test Co', 'sniptest.in') RETURNING id")
        for role_id, name, email in PEOPLE:
            await conn.execute("INSERT INTO users(company_id, role_id, full_name, email, is_active) VALUES ($1, $2, $3, $4, true)",
                               company, role_id, name, email)
        print(f"seeded company {company} with {len(PEOPLE)} people")
    finally:
        await conn.close()


asyncio.run(main())
