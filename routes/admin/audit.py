"""The admin's Audit log: who did what to what, and when (Phase 20; PRD "audit_log, append-only").

    GET /admin/audit    newest first: event, who did it, what it was done to, when, details.
                        ?event=link.shared to filter (or a prefix with a dot: ?event=user.); ?before=<id> for more

Company admins only, and only their own company's rows (row-level security on audit_log). The audit worker
writes one row per event (services/admin/audit.py); nobody can change or delete a row, not even through the app.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import AuditLog, User
from middleware.errors import unexpected
from middleware.permissions import Action, require

router = APIRouter(prefix="/admin/audit", tags=["audit log"])

admin_only = require(Action.MANAGE_USERS)


@router.get("")
async def audit_log(event: str | None = Query(None, max_length=100), before: int | None = Query(None, gt=0),
                    limit: int = Query(50, ge=1, le=200), admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        query = (select(AuditLog, User.full_name).outerjoin(User, User.id == AuditLog.actor_id)
                 .where(AuditLog.company_id == admin.company_id))
        if event:
            query = query.where(AuditLog.event.startswith(event, autoescape=True) if event.endswith(".")
                                else AuditLog.event == event)
        if before:
            query = query.where(AuditLog.id < before)
        rows = (await db.execute(query.order_by(AuditLog.id.desc()).limit(limit + 1))).all()
        events = list(await db.scalars(select(AuditLog.event).where(AuditLog.company_id == admin.company_id)
                                       .group_by(AuditLog.event).order_by(AuditLog.event)))
        return {
            "entries": [{
                "id": row.id, "event": row.event, "actor_id": row.actor_id,
                "actor": name, "target": row.target,  # actor None: Snip itself (a reminder), or nobody signed in
                "at": row.at.isoformat(), "details": row.details,
            } for row, name in rows[:limit]],
            "events": events,  # every kind this company has, for the filter
            "total": await db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.company_id == admin.company_id)),
            "next_before": rows[limit - 1][0].id if len(rows) > limit else None,
        }
    except Exception as exc:
        raise await unexpected(db, "loading the audit log", exc) from exc
