"""Starts the app.   Run:  uvicorn main:app --reload    Docs: http://127.0.0.1:8000/docs"""

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from middleware.errors import register_error_handlers
from routes import auth, companies, password, rbac

app = FastAPI(title="Alpha Authentication")

register_error_handlers(app)

app.include_router(companies.router)
app.include_router(auth.router)
app.include_router(password.router)
app.include_router(rbac.router)


@app.get("/health")
async def health(db: AsyncSession = Depends(get_db)):
    # If Postgres is down this line fails, and the error handler answers 503 DB_NOT_ACTIVE.
    await db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "active"}
