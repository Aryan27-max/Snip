"""Makes the company email a user gets when they activate their account.

    initials of the full name + 4 random digits + @ + company domain
    "Aryan Gupta" at oracle.com → ag2045@oracle.com
    "Riya"        at oracle.com → ri7731@oracle.com   (one word: first two letters)

This address is what the user logs in with. It's generated, not a real mailbox, so every
email we send still goes to the user's personal email.
"""

import re
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import User
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.company_email")

MAX_TRIES = 50  # 9000 numbers per prefix: 50 misses in a row means it's (nearly) full


def initials(full_name: str) -> str:
    words = re.findall(r"[a-z]+", full_name.lower())  # letters only: "Anne-Marie O'Neil" → anne, marie, o, neil
    if not words:
        return "u"
    if len(words) == 1:
        return words[0][:2]
    return words[0][0] + words[-1][0]  # first and last name


async def generate_company_email(db: AsyncSession, full_name: str, domain: str) -> str:
    """Tries random 4-digit numbers until it finds an address nobody has."""
    prefix = initials(full_name)
    for _ in range(MAX_TRIES):
        email = f"{prefix}{secrets.randbelow(9000) + 1000}@{domain}"  # 1000-9999
        taken = await db.scalar(select(User.id).where(User.company_email == email))
        if taken is None:
            return email
    # Never loop forever: almost every number for these initials is taken.
    log.error("No free company email for prefix %r at %s after %d tries", prefix, domain, MAX_TRIES)
    raise AppError(503, "COMPANY_EMAIL_UNAVAILABLE", "We couldn't make a company email right now. Please try again.")
