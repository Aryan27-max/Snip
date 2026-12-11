"""Routes: register a company, check if a company exists."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import Company
from middleware.errors import AppError

router = APIRouter(prefix="/companies", tags=["companies"])


class CompanyIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)


async def find_company(db: AsyncSession, name: str) -> Company | None:
    """The async 'check if company exists' call. Also used by /auth/register."""
    return await db.scalar(select(Company).where(Company.name == name))


@router.post("/register", status_code=201)
async def register_company(body: CompanyIn, db: AsyncSession = Depends(get_db)):
    if await find_company(db, body.name):
        raise AppError(409, "COMPANY_ALREADY_EXISTS", f"'{body.name}' is already registered.")

    company = Company(name=body.name)
    db.add(company)
    await db.commit()
    return {"id": company.id, "name": company.name}


@router.get("/{name}/exists")
async def company_exists(name: str, db: AsyncSession = Depends(get_db)):
    return {"company": name, "exists": await find_company(db, name) is not None}
