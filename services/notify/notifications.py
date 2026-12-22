"""In-app notifications, and each person's choice of in-app and/or email (Phase 20; PRD FR-N1, N2, N4, AC19).

THE NOTIFICATION WORKER takes events from notify.inapp. That queue is bound to the event types people are told
about (services/messaging/rabbit.py); the code that publishes an event doesn't know this worker exists (FR-N4).

    event               who is told                                  default
    link.shared         the Viewer it was shared with                in-app + email
    share.expiring      the Viewer, and whoever shared it            in-app
    link.updated        the link's owner (a change of owner: the old and the new owner)   in-app
    link.deleted        the link's owner (moved to Trash)            in-app
    link.spike          the link's owner and its workspace's coordinators   in-app + email
    user.disabled       the company's coordinators                   in-app
    invite.expiring     the admin who sent the invite                in-app
    report.ready        the person who asked for the report          in-app; email if they ticked "Email me
                                                                     when it's ready" (it sets the default)
    report.failed       the person who asked for the report          in-app
    system.warning      the admins of the company that runs Snip     in-app + email
                        (OPS_COMPANY_DOMAIN): a dead letter, or a queue growing for 5 minutes (Phase 22, FR-OPS2)

Nobody is told about their own action: editing your own link sends you nothing. People who can't sign in
(disabled, or invited but not active yet) are skipped.

For each person, their choice for that kind (notification_prefs, or the default above):
    in-app → one row in notifications. UNIQUE (user_id, event_id): never two for one event
    email  → one email.send message (template "notice") whose event_id is DERIVED from the event's
             (services/messaging/events.py, derived_id): handling the same event again makes the same email, and the
             email worker sends one event_id once. Report emails are bulk mail: they go at priority 1, after
             sign-in codes (9) and other notices (5) (FR-N3)
All of it in one transaction with processed_events (consumer "notify"): a second delivery of the same event
does nothing at all. That is AC19: one share → one notice and one email for the Viewer, even if delivered twice.

SECURITY: sign-in codes and password resets are always emailed and are not a choice (PUT /notifications/prefs
answers 422 for them, and the table refuses a row for them).
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

import config
from database.models import Notification, NotificationPref, Role, User, WorkspaceMember
from middleware.logs import get_logger
from middleware.permissions import ADMIN, COORDINATOR, MEMBER, VIEWER
from services.messaging import rabbit
from services.notify import mailer
from services.messaging.events import Event, derived_id

log = get_logger("services.notify.notifications")

CONSUMER = "notify"  # its name in processed_events
QUEUE = next(q for q in rabbit.QUEUES if q.name == "notify.inapp")


@dataclass(frozen=True)
class Kind:
    label: str  # how the Notifications page names it
    roles: tuple[str, ...]  # who can get this kind: the page shows a person only theirs
    in_app: bool = True  # the defaults, until the person chooses
    email: bool = False
    bulk: bool = False  # its emails are bulk mail: the lowest priority (FR-N3)


KINDS = {
    "link.shared": Kind("A link is shared with me", (VIEWER,), email=True),
    "share.expiring": Kind("A share ends tomorrow", (VIEWER, COORDINATOR, MEMBER)),
    "link.updated": Kind("Someone else changes my link or gives it to me", (COORDINATOR, MEMBER)),
    "link.deleted": Kind("Someone else moves my link to Trash", (COORDINATOR, MEMBER)),
    "link.spike": Kind("A link is so busy that visitors are refused", (COORDINATOR, MEMBER), email=True),
    "user.disabled": Kind("Someone in the company is disabled", (COORDINATOR,)),
    "invite.expiring": Kind("An invite I sent expires soon", (ADMIN,)),
    "report.ready": Kind("A report I asked for is ready", (COORDINATOR, MEMBER, VIEWER), email=True, bulk=True),
    "report.failed": Kind("A report I asked for couldn't be made", (COORDINATOR, MEMBER, VIEWER), bulk=True),
    # Only the admins of the company that runs Snip get these (services/admin/system_health.py; the event is only ever
    # for that company), and only they see the choice (routes/notify/notifications.py).
    "system.warning": Kind("Snip's queues need a look (System health)", (ADMIN,), email=True),
}
SECURITY = {"sign_in_code": "Sign-in codes", "password_reset": "Password resets"}  # always emailed, for everyone


@dataclass(frozen=True)
class Notice:
    user_id: int
    title: str
    body: str
    link: str  # a page of the app
    email: bool | None = None  # set: replaces the person's email choice for this one (a report's "Email me")


def _day(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d %b %Y")


async def _coordinators_of_workspace(db: AsyncSession, workspace_id: int) -> list[int]:
    return list(await db.scalars(select(WorkspaceMember.user_id).where(
        WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == COORDINATOR)))


async def _people_with_role(db: AsyncSession, role: str) -> list[int]:
    return list(await db.scalars(select(User.id).join(Role, Role.id == User.role_id).where(
        Role.name == role, User.is_active, User.disabled_at.is_(None)).order_by(User.id)))


async def recipients(db: AsyncSession, event: Event) -> list[Notice]:
    """Who hears about this event, and what each of them reads."""
    p = event.payload
    who, label = p.get("actor_name") or "Someone", p.get("label") or "a link"
    page = f"/links/{p.get('link_id')}"
    match event.type:
        case "link.shared":
            if p.get("again"):
                return [Notice(p["viewer_id"], f"{who} changed how long you can see {label}",
                               f"You can now see it until {_day(p['expires_at'])}.", "/shared")]
            return [Notice(p["viewer_id"], f"{who} shared a link with you",
                           f"{label}: you can see it and its clicks until {_day(p['expires_at'])}.", "/shared")]
        case "share.expiring":
            ends = _day(p["expires_at"])
            notices = [Notice(p["viewer_id"], f"Your access to {label} ends tomorrow",
                              f"It ends on {ends}. Ask whoever shared it with you if you need it longer.", "/shared")]
            if p.get("shared_by"):
                notices.append(Notice(p["shared_by"], f"{p.get('viewer_name') or 'A Viewer'}'s access to {label} ends tomorrow",
                                      f"It ends on {ends}. Share it again to give them longer.", page))
            return notices
        case "link.updated" if p.get("action") == "owner_changed":
            notices = [Notice(p["owner_id"], f"{who} gave you the link {label}", "It's yours now: you can edit, share or delete it.", page)]
            if p.get("previous_owner_id"):
                notices.append(Notice(p["previous_owner_id"], f"{who} gave your link {label} to {p.get('owner_name') or 'someone else'}",
                                      "It isn't yours any more. You still see it in its workspace.", page))
            return notices
        case "link.updated":
            changed = ", ".join(p.get("detail") or {}) or "its details"
            return [Notice(p["owner_id"], f"{who} changed your link {label}", f"Changed: {changed}.", page)]
        case "link.deleted":
            return [Notice(p["owner_id"], f"{who} moved your link {label} to Trash",
                           f"It stopped working at once. It can be restored from Trash for {config.TRASH_DAYS} days.", "/trash")]
        case "link.spike":
            people = [p["owner_id"], *await _coordinators_of_workspace(db, p["workspace_id"])]
            return [Notice(user_id, f"{label} is refusing visitors",
                           "It went over 5,000 clicks in a minute, so the rest of that minute's visitors were turned away. "
                           "A campaign doing very well, or someone hammering it.", page) for user_id in people]
        case "user.disabled":
            return [Notice(user_id, f"{p.get('user_name') or 'Someone'} was disabled",
                           "Their links stay where they are. You can give them to someone else from Links → Owner disabled.",
                           "/links?view=owner_disabled") for user_id in await _people_with_role(db, COORDINATOR)]
        case "report.ready":
            size = p.get("file_bytes") or 0
            size_text = f"{size / 1_000_000:.1f} MB" if size >= 1_000_000 else f"{max(1, round(size / 1000))} KB"
            return [Notice(p["user_id"], f"Your report is ready: {p.get('label') or 'a report'}",
                           f"{str(p.get('format', '')).upper()} · {size_text}. Download it from Reports until "
                           f"{_day(p['expires_at'])}.", "/reports", email=p.get("email"))]
        case "report.failed":
            return [Notice(p["user_id"], f"Your report couldn't be made: {p.get('label') or 'a report'}",
                           f"{p.get('reason') or 'Something went wrong.'} It was tried {p.get('attempts') or 1} time(s). "
                           "You can try again from Reports.", "/reports")]
        case "system.warning":
            return [Notice(user_id, p.get("title") or "Snip's queues need a look", p.get("text") or "", "/admin/system")
                    for user_id in await _people_with_role(db, ADMIN)]
        case "invite.expiring":
            admins = await _people_with_role(db, ADMIN)
            to = [p["sent_by"]] if p.get("sent_by") in admins else admins  # the admin who sent it, if still an admin
            return [Notice(user_id, f"{p.get('user_name') or 'Someone'}'s invite expires in {config.INVITE_REMINDER_HOURS} hours",
                           "They haven't accepted it yet. You can resend it from Users.", "/admin/users") for user_id in to]
    return []


async def choices(db: AsyncSession, user_ids: list[int], event_type: str) -> dict[int, tuple[bool, bool]]:
    """(in-app, email) per person for this kind: their saved choice, or the kind's default."""
    kind = KINDS[event_type]
    saved = {pref.user_id: (pref.in_app, pref.email) for pref in await db.scalars(
        select(NotificationPref).where(NotificationPref.user_id.in_(user_ids), NotificationPref.event_type == event_type))}
    return {user_id: saved.get(user_id, (kind.in_app, kind.email)) for user_id in user_ids}


async def deliver(db: AsyncSession, event: Event) -> None:
    """The work for one event from notify.inapp (run once per event: processed_events, consumer "notify")."""
    if event.type not in KINDS:
        return  # nothing for people to read (a queue bound to more than this worker knows)
    actor = event.payload.get("actor_id")
    notices: dict[int, Notice] = {}
    for notice in await recipients(db, event):
        if notice.user_id and notice.user_id != actor:  # nobody is told about their own action
            notices.setdefault(notice.user_id, notice)  # one notice per person (an owner who's also a coordinator)
    if not notices:
        return
    people = {u.id: u for u in await db.scalars(select(User).where(User.id.in_(notices)))}
    wanted = await choices(db, list(notices), event.type)
    told = 0
    for user_id, notice in notices.items():
        person = people.get(user_id)
        if person is None or not person.is_active or person.disabled_at is not None:
            continue  # can't sign in: nothing to read
        told += 1
        in_app, email = wanted[user_id]
        if notice.email is not None:
            email = notice.email
        if in_app:
            await db.execute(insert(Notification).values(
                user_id=user_id, company_id=event.company_id, event_id=event.event_id, type=event.type,
                title=notice.title[:200], body=notice.body[:500], link=notice.link,
            ).on_conflict_do_nothing(constraint="notifications_once_per_event"))
        if email:
            await mailer.queue_notice(person, notice.title, notice.body, notice.link, derived_id(event.event_id, f"email:{user_id}"),
                                      bulk=KINDS[event.type].bulk)
    log.info("%s (event %s): told %d person(s)", event.type, event.event_id, told)


async def consume(stop: asyncio.Event) -> None:
    """The worker's notification consumer, until `stop` is set. A failure retries at +5 s, +30 s, +2 min."""
    await rabbit.consume(QUEUE, CONSUMER, deliver, stop)
