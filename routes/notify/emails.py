"""The admin's Email log: every email the worker tried to send, and Retry (Phase 17; PRD FR-EM4, FR-EM5).

    GET  /admin/emails                   the log, newest first: template, recipient, attempt n/4, the mail
                                         server's last answer, next try, status. ?status=failed to filter;
                                         ?before=<id> for the next page
    POST /admin/emails/{id}/retry        a failed email back into email.send, same event_id → 202
    POST /admin/emails/retry-failed      every failed email of the company → 202 {"retried": n, "missing": n}

Company admins only, and only their own company's emails (row-level security on email_log). The subject and
body are never shown or stored: they hold sign-in codes and one-time links.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import EmailLog, User
from middleware.errors import AppError, unexpected
from middleware.permissions import Action, require
from services.notify.email_worker import MAX_ATTEMPTS, retry_failed

router = APIRouter(prefix="/admin/emails", tags=["email log"])

admin_only = require(Action.MANAGE_USERS)
Status = Literal["queued", "sent", "retrying", "failed"]


def _row(email: EmailLog) -> dict:
    iso = lambda value: value.isoformat() if value else None  # noqa: E731
    return {
        "id": email.id,
        "event_id": email.event_id,
        "template": email.template,
        "recipient": email.recipient,
        "priority": email.priority,
        "status": email.status,
        "attempts": email.attempts,
        "max_attempts": MAX_ATTEMPTS,
        "last_response": email.last_response,
        "next_try_at": iso(email.next_try_at),
        "created_at": iso(email.created_at),
        "sent_at": iso(email.sent_at),
        "can_retry": email.status == "failed",
    }


@router.get("")
async def email_log(status: Status | None = None, before: int | None = Query(None, gt=0), limit: int = Query(50, ge=1, le=200),
                    admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        query = select(EmailLog).where(EmailLog.company_id == admin.company_id)
        if status:
            query = query.where(EmailLog.status == status)
        if before:
            query = query.where(EmailLog.id < before)
        emails = (await db.scalars(query.order_by(EmailLog.id.desc()).limit(limit))).all()
        counts = dict((await db.execute(select(EmailLog.status, func.count()).where(EmailLog.company_id == admin.company_id)
                                        .group_by(EmailLog.status))).all())
        return {
            "emails": [_row(email) for email in emails],
            "counts": {name: counts.get(name, 0) for name in ("queued", "sent", "retrying", "failed")},
            "next_before": emails[-1].id if len(emails) == limit else None,
        }
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "reading the email log", exc) from exc


@router.post("/retry-failed", status_code=202)
async def retry_all_failed(admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        result = await retry_failed(db)
        return {"retried": len(result["retried"]), "missing": len(result["missing"])}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "retrying the failed emails", exc) from exc


@router.post("/{email_id}/retry", status_code=202)
async def retry_one(email_id: int, admin: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    try:
        email = await db.get(EmailLog, email_id)
        if email is None or email.company_id != admin.company_id:  # other companies' emails don't exist for you
            raise AppError(404, "EMAIL_NOT_FOUND", "No email with that id in your company.")
        if email.status != "failed":
            raise AppError(409, "EMAIL_NOT_FAILED", f"Only failed emails can be retried; this one is {email.status}.")
        result = await retry_failed(db, [email_id])
        if not result["retried"]:
            raise AppError(409, "EMAIL_NOT_IN_DLQ", "This email can't be retried: it's no longer in the dead-letter queue.")
        return {"id": email_id, "status": "queued"}
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "retrying the email", exc) from exc
