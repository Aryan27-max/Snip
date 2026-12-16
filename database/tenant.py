"""Who is asking, told to Postgres, so row-level security (RLS) can filter every query (PRD FR-T4).

The app connects as the role snip_app, which is NOT a superuser and can't bypass RLS (migration 0011).
Every table with company data has policies like "company_id = snip_company()", where snip_company() reads
a setting of the current transaction. This file sets those settings:

    snip.company_id   which company's rows are visible at all
    snip.user_id      whose personal rows (sessions, codes, links) are visible
    snip.role         admin / coordinator / member / viewer, or "system" (see below)

With nothing set, every policy is false: a query that forgot to say who is asking sees no rows at all.

"system" is the app acting for no particular person, still inside ONE company: sign-up (the company has no
active admin yet), the clean-up job, and a Snip Cloud app redeeming a code at /oauth/token.

Before sign-in we don't know the company yet. snip_find(kind, secret) answers just that, from something only
the right person holds (their email, session cookie, emailed link, Google id…), and returns two numbers:
the company and the person. It runs with the table owner's rights (SECURITY DEFINER) and can't return rows.

The settings are transaction-local (they vanish at COMMIT, so a pooled connection never carries them to
the next request). The after_begin hook below puts them back at the start of every new transaction.
"""

from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import Session

from database.models import User

SYSTEM = "system"
KINDS = ("email", "google", "session", "link", "oauth_code", "client", "domain", "company_name")

_APPLY = text(
    "SELECT set_config('snip.company_id', :company, true), set_config('snip.user_id', :user, true), "
    "set_config('snip.role', :role, true)"
)


def _values(session) -> dict:
    company, user, role = session.info.get("snip", (None, None, None))
    return {"company": str(company or ""), "user": str(user or ""), "role": role or ""}


@event.listens_for(Session, "after_begin")
def _apply_on_begin(session, transaction, connection):
    """Every transaction starts with the current context (an empty one if none was set)."""
    connection.execute(_APPLY, _values(session))


async def use_context(db: AsyncSession, company_id: int | None, user_id: int | None = None, role: str | None = None) -> None:
    """From now on, this request's queries see company_id's rows (and user_id's personal rows)."""
    db.info["snip"] = (company_id, user_id, role)
    if db.in_transaction():  # already inside a transaction: change it now, not just at the next one
        await db.execute(_APPLY, _values(db.sync_session))


async def apply_context(connection: AsyncConnection, company_id: int | None, user_id: int | None = None, role: str | None = None) -> None:
    """The same, for a plain connection inside a transaction (engine.begin()): the hot paths that skip the
    ORM session (the redirect and the click worker). Lasts until that transaction ends."""
    await connection.execute(_APPLY, {"company": str(company_id or ""), "user": str(user_id or ""), "role": role or ""})


async def use_person(db: AsyncSession, user: User) -> None:
    """Act as this signed-in (or just identified) person."""
    await use_context(db, user.company_id, user.id, user.role.name)


async def find_owner(db: AsyncSession, kind: str, value: str) -> tuple[int | None, int | None]:
    """(company id, user id) that own this email / session hash / link hash / client id …, or (None, None).
    Domains, company names and client ids have no person: user id is None."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    row = (await db.execute(text("SELECT company_id, user_id FROM snip_find(:kind, :value)"), {"kind": kind, "value": value})).first()
    return (row.company_id, row.user_id) if row else (None, None)


async def person_by(db: AsyncSession, kind: str, value: str) -> User | None:
    """The person who owns this email / Google id / session hash / link hash, now acting as them; or None
    (and the context is left empty, so nothing else is visible either)."""
    company_id, user_id = await find_owner(db, kind, value)
    if user_id is None:
        await use_context(db, None)
        return None
    await use_context(db, company_id, user_id)  # enough to read their own row …
    user = await db.scalar(select(User).where(User.id == user_id))
    await use_person(db, user)  # … then with their role
    return user


async def use_company_of(db: AsyncSession, kind: str, value: str, role: str | None = None) -> int | None:
    """Look inside the company that owns this client id / domain / company name. Returns its id or None."""
    company_id, _ = await find_owner(db, kind, value)
    await use_context(db, company_id, None, role if company_id else None)
    return company_id


async def company_ids(db: AsyncSession) -> list[int]:
    """Every company's id: for the clean-up job, which then visits each company as "system"."""
    return list(await db.scalars(text("SELECT snip_company_ids()")))
