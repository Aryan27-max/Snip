"""Routes: the Notifications page (Phase 20; PRD FR-N1, FR-N2).

    GET  /notifications             my notices, newest first, and how many are unread. ?before=<id> for older ones
    POST /notifications/read-all    marks all of mine read → 204
    POST /notifications/{id}/read   marks one read (opening it) → 204
    GET  /notifications/prefs       for each kind of notice I can get: in-app and/or email; plus the always-on ones
    PUT  /notifications/prefs       {event_type, in_app, email} → my choices. 422 for sign-in codes and resets:
                                    those emails are always sent

The list loads when the page opens; nothing is pushed live (no websockets or webhooks, FR-N5).
Row-level security: a person only ever reads and changes their own notices and choices (migration 0020).
Notices are added by the notification worker (services/notify/notifications.py), never by these routes.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from database.db import get_db
from database.models import Notification, NotificationPref, User
from middleware.auth import get_current_user
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger
from services.notify.notifications import KINDS, SECURITY
from middleware.permissions import sees_system_health
from services.admin.system_health import WARNING

router = APIRouter(prefix="/notifications", tags=["notifications"])
log = get_logger("routes.notify.notifications")


def _row(notice: Notification) -> dict:
    return {
        "id": notice.id,
        "type": notice.type,
        "title": notice.title,
        "body": notice.body,
        "link": notice.link,
        "read": notice.read_at is not None,
        "created_at": notice.created_at.isoformat(),
    }


@router.get("")
async def feed(before: int | None = Query(None, gt=0), limit: int = Query(30, ge=1, le=50),
               me: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        query = select(Notification).where(Notification.user_id == me.id)
        if before:
            query = query.where(Notification.id < before)
        notices = (await db.scalars(query.order_by(Notification.id.desc()).limit(limit + 1))).all()
        unread = await db.scalar(select(func.count()).select_from(Notification)
                                 .where(Notification.user_id == me.id, Notification.read_at.is_(None)))
        return {
            "notifications": [_row(n) for n in notices[:limit]],
            "unread": unread,
            "next_before": notices[limit - 1].id if len(notices) > limit else None,  # None: nothing older
        }
    except Exception as exc:
        raise await unexpected(db, "loading your notifications", exc) from exc


@router.post("/read-all", status_code=204)
async def read_all(me: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        done = await db.execute(update(Notification).where(Notification.user_id == me.id, Notification.read_at.is_(None))
                                .values(read_at=datetime.now(timezone.utc)))
        await db.commit()
        log.info("User %s marked %d notification(s) read", me.id, done.rowcount)
        return Response(status_code=204)
    except Exception as exc:
        raise await unexpected(db, "marking your notifications read", exc) from exc


@router.post("/{notification_id}/read", status_code=204)
async def read_one(notification_id: int, me: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        done = await db.execute(update(Notification).where(Notification.id == notification_id, Notification.user_id == me.id)
                                .values(read_at=func.coalesce(Notification.read_at, func.now())))
        if done.rowcount == 0:  # not yours (row-level security hides it), or no such notice
            raise AppError(404, "NOTIFICATION_NOT_FOUND", "There's no such notification.")
        await db.commit()
        return Response(status_code=204)
    except AppError:
        raise
    except Exception as exc:
        raise await unexpected(db, "marking the notification read", exc) from exc


# ---------- Choices: in-app and/or email, per kind (FR-N2) ----------


def kinds_for(me: User) -> list[str]:
    """The kinds of notice this person can get, in the page's order (a Viewer never owns a link ...)."""
    return [event_type for event_type, kind in KINDS.items() if me.role.name in kind.roles
            and (event_type != WARNING or sees_system_health(me))]  # System health's warnings: the operator's admins only


async def my_prefs(db: AsyncSession, me: User) -> dict:
    saved = {p.event_type: p for p in await db.scalars(select(NotificationPref).where(NotificationPref.user_id == me.id))}
    choices = []
    for event_type in kinds_for(me):
        kind, mine = KINDS[event_type], saved.get(event_type)
        choices.append({"event_type": event_type, "label": kind.label,
                        "in_app": mine.in_app if mine else kind.in_app, "email": mine.email if mine else kind.email,
                        "default": {"in_app": kind.in_app, "email": kind.email}, "locked": False})
    always = [{"event_type": event_type, "label": label, "in_app": False, "email": True, "locked": True}
              for event_type, label in SECURITY.items()]
    return {"prefs": choices, "always_on": always}


@router.get("/prefs")
async def get_prefs(me: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await my_prefs(db, me)
    except Exception as exc:
        raise await unexpected(db, "loading your notification choices", exc) from exc


class PrefIn(BaseModel):
    event_type: str
    in_app: bool
    email: bool


@router.put("/prefs")
async def set_pref(body: PrefIn, me: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if body.event_type in SECURITY:
        raise AppError(422, "ALWAYS_ON", f"{SECURITY[body.event_type]} are always emailed: they keep your account safe.")
    if body.event_type not in kinds_for(me):
        raise AppError(422, "UNKNOWN_NOTIFICATION", "There's no such kind of notification for you.")
    try:
        kind = KINDS[body.event_type]
        if (body.in_app, body.email) == (kind.in_app, kind.email):  # back to the default: no row needed
            await db.execute(NotificationPref.__table__.delete().where(
                NotificationPref.user_id == me.id, NotificationPref.event_type == body.event_type))
        else:
            values = {"in_app": body.in_app, "email": body.email, "updated_at": func.now()}
            await db.execute(insert(NotificationPref).values(user_id=me.id, company_id=me.company_id,
                                                             event_type=body.event_type, **values)
                             .on_conflict_do_update(index_elements=["user_id", "event_type"], set_=values))
        await db.commit()
        log.info("User %s set %s to in-app=%s email=%s", me.id, body.event_type, body.in_app, body.email)
        return await my_prefs(db, me)
    except Exception as exc:
        raise await unexpected(db, "saving your notification choice", exc) from exc
