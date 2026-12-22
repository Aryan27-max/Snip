"""System health (Phase 22; PRD FR-OPS1, FR-OPS2): what every queue is doing, for the people who run Snip.

WHO SEES IT. The numbers are every company's traffic added together, so only the admins of the company that runs
Snip see the page and get its warnings: the company whose domain is OPS_COMPANY_DOMAIN. Every other company's
admins get 403 (and no menu entry). Not set: nobody. What a message says is never read or shown, only counts.

WHERE THE NUMBERS COME FROM (FR-OPS1)
    RabbitMQ   its management API, GET /api/queues/<vhost>, as RABBITMQ_URL's user (read-only "monitoring" tag):
               per queue, messages ready and unacked, consumers, messages in and acked per second (RabbitMQ
               averages those over its last few seconds), and the queue's state
    Kafka      the clicks run on Kafka here, not on a RabbitMQ queue (the PRD's clicks.write): how far the click
               writer's group has got (services/messaging/kafka.py, progress). Its "ready" is the lag (published, not saved
               yet); its rates are how far the topic's end and the group's offset moved between two samples

THE WORKER SAMPLES every HEALTH_SAMPLE_SECONDS (10 s) and keeps HEALTH_HISTORY_MINUTES (60) of samples in Redis,
for the click-queue chart, the click rates and the "growing" warning. One worker samples at a time (a lock),
however many run. The page shows the newest sample. With no fresh one (the worker is down), the API asks RabbitMQ
and Kafka itself, so the table is still right, and the page says the chart and the warnings are paused.

WARNINGS (FR-OPS2)
    dead letters   a .dlq queue holds messages: they failed for good (FR-MQ7) and wait for someone to look
    growing        a work queue, or the clicks, was deeper at every minute mark than the minute before, for
                   HEALTH_GROWING_MINUTES (5) minutes in a row: 12 → 40 → 95 → 160 → 240 → 410. Minute marks,
                   not every sample, so the ordinary ups and downs of a busy queue don't count
The retry and wait queues (trash.erase.wait holds every erase for 30 days) hold messages on purpose: never
"growing". A warning that starts is told to the operator company's admins: a system.warning event (outbox →
notify.inapp: in-app and email by default; and the audit log). Once per warning while it lasts; one that clears
and comes back within HEALTH_QUIET_MINUTES (60) isn't told again.

IN REDIS
    snip:health:latest       the newest sample, whole (JSON)
    snip:health:samples      the last hour of samples, newest first, only what the chart and the warnings need
    snip:health:sampler      the lock: some worker sampled less than HEALTH_SAMPLE_SECONDS ago
    snip:health:active       the warnings on now → since when (a hash), for the page
    snip:health:told:<key>   a warning already told; expires HEALTH_QUIET_MINUTES after the warning clears
"""

import asyncio
import json
import time
from datetime import UTC, datetime
from urllib.parse import quote, unquote, urlsplit

import httpx

import config
from database.db import SessionLocal
from database.redis import HEARTBEAT_KEY, redis
from database.tenant import SYSTEM, find_owner, use_context
from middleware.logs import get_logger
from services.messaging import kafka, outbox, rabbit

log = get_logger("services.admin.system_health")

LATEST_KEY = "snip:health:latest"
SAMPLES_KEY = "snip:health:samples"
SAMPLER_KEY = "snip:health:sampler"
ACTIVE_KEY = "snip:health:active"
TOLD_KEY = "snip:health:told:"
WARNING = "system.warning"  # the event that tells the admins (services/notify/notifications.py)
CLICKS = "clicks"  # the click stream's row on the page

WORK = [queue.name for queue in rabbit.QUEUES]  # the queues workers read: the only ones that can be "growing"
DLQS = {queue.dlq: queue.name for queue in rabbit.QUEUES}
RETRIES = {name: queue.name for queue in rabbit.QUEUES for name in queue.retry_queues}
WAITS = {queue.name: queue.target for queue in rabbit.WAIT_QUEUES}
COLUMNS = ("name,messages_ready,messages_unacknowledged,consumers,state,"
           "message_stats.publish_details.rate,message_stats.ack_details.rate")
LABELS = {
    CLICKS: "Clicks: saved to Postgres", "email.send": "Emails", "notify.inapp": "Notifications",
    "audit.write": "Audit log", "reports.build": "Reports", "trash.erase": "Trash: erase after 30 days",
    "later.due": "Reminders",
}


# ---------- 1. One look at everything ----------


def _management() -> tuple[str, str, tuple[str, str]]:
    """RabbitMQ's management API: (address, vhost, (user, password)), all from RABBITMQ_URL."""
    url = urlsplit(config.RABBITMQ_URL)
    host = url.hostname or "127.0.0.1"
    base = config.RABBITMQ_MANAGEMENT_URL or f"http://{f'[{host}]' if ':' in host else host}:15672"
    vhost = unquote(url.path[1:]) if len(url.path) > 1 else "/"
    return base, vhost, (unquote(url.username or "guest"), unquote(url.password or "guest"))


_PROBLEM = {"rabbitmq": None}  # what went wrong last time: logged once, not every 10 seconds


def _note(problem: str | None) -> None:
    if problem != _PROBLEM["rabbitmq"]:
        if problem:
            log.warning("Can't read RabbitMQ's queues: %s", problem)
        else:
            log.info("RabbitMQ's management API answers again")
        _PROBLEM["rabbitmq"] = problem


async def rabbit_queues() -> dict[str, dict] | None:
    """Every queue in our vhost: {name: {ready, unacked, consumers, in, acked, state}}. None if the management API
    can't be asked (RabbitMQ down, its management plugin off, or a user without the monitoring tag)."""
    base, vhost, auth = _management()
    try:
        async with httpx.AsyncClient(timeout=config.BROKER_TIMEOUT_SECONDS) as client:
            response = await client.get(f"{base}/api/queues/{quote(vhost, safe='')}", params={"columns": COLUMNS}, auth=auth)
        if response.status_code in (401, 403):
            _note(f"{response.status_code} from {base}: RABBITMQ_URL's user needs the monitoring tag "
                  "(rabbitmqctl set_user_tags <user> monitoring)")
            return None
        response.raise_for_status()
        rows = response.json()
    except Exception as exc:
        _note(f"{type(exc).__name__} from {base} (is RabbitMQ running, with its management plugin?)")
        return None
    _note(None)
    queues = {}
    for row in rows:
        stats = row.get("message_stats") or {}
        queues[row["name"]] = {
            "ready": int(row.get("messages_ready") or 0), "unacked": int(row.get("messages_unacknowledged") or 0),
            "consumers": int(row.get("consumers") or 0), "state": str(row.get("state") or "unknown"),
            "in": round(float((stats.get("publish_details") or {}).get("rate") or 0), 2),
            "acked": round(float((stats.get("ack_details") or {}).get("rate") or 0), 2),
        }
    return queues


async def collect() -> dict:
    """A sample: RabbitMQ's queues (None if it can't be asked) and the click stream (None if Kafka can't), now."""
    queues, clicks = await asyncio.gather(rabbit_queues(), kafka.progress(kafka.click_writer_group(), kafka.CLICKS.full_name))
    return {"at": round(time.time(), 3), "queues": queues, "clicks": clicks}


def _slim(sample: dict) -> dict:
    """What the history keeps of a sample: the work queues' depths and the click stream's offsets."""
    queues = sample["queues"]
    depth = None if queues is None else {name: queues[name]["ready"] + queues[name]["unacked"] for name in WORK if name in queues}
    return {"at": sample["at"], "depth": depth, "clicks": sample["clicks"]}


async def store(sample: dict) -> None:
    keep = max(1, round(config.HEALTH_HISTORY_MINUTES * 60 / config.HEALTH_SAMPLE_SECONDS))
    async with redis().pipeline(transaction=True) as pipe:
        pipe.set(LATEST_KEY, json.dumps(sample))
        pipe.lpush(SAMPLES_KEY, json.dumps(_slim(sample)))
        pipe.ltrim(SAMPLES_KEY, 0, keep - 1)
        await pipe.execute()


async def history() -> list[dict]:
    """The kept samples, newest first."""
    return [json.loads(entry) for entry in await redis().lrange(SAMPLES_KEY, 0, -1)]


# ---------- 2. Warnings (FR-OPS2): the same rules for the page and for the worker ----------


def _depth(entry: dict, name: str) -> int | None:
    if name == CLICKS:
        return None if entry.get("clicks") is None else entry["clicks"]["behind"]
    return (entry.get("depth") or {}).get(name)


def depth_at(history: list[dict], name: str, at: float) -> int | None:
    """`name`'s depth in the sample nearest the time `at`, if one is within a sample's time of it."""
    best: tuple[float, int] | None = None
    for entry in history:
        gap = abs(entry["at"] - at)
        value = _depth(entry, name)
        if gap <= config.HEALTH_SAMPLE_SECONDS and value is not None and (best is None or gap < best[0]):
            best = (gap, value)
    return None if best is None else best[1]


def minute_marks(history: list[dict], name: str, now: float) -> list[int] | None:
    """`name`'s depth at every minute mark of the last HEALTH_GROWING_MINUTES, oldest first; None if one is missing
    (the worker wasn't sampling then, or the broker couldn't be asked)."""
    marks = [depth_at(history, name, now - 60 * back) for back in range(config.HEALTH_GROWING_MINUTES, -1, -1)]
    return None if any(mark is None for mark in marks) else marks


def growing(marks: list[int] | None) -> bool:
    """Deeper at every minute mark than at the one before."""
    return marks is not None and all(later > earlier for earlier, later in zip(marks, marks[1:]))


def _many(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def assess(sample: dict, history: list[dict]) -> list[dict]:
    """The warnings on now: dead letters, and queues that kept growing (FR-OPS2). Each has a key (one per problem),
    the queue, a title and a sentence for people. Pure: the page and the worker agree."""
    found = []
    queues = sample.get("queues") or {}
    for dlq, work in DLQS.items():
        count = queues[dlq]["ready"] + queues[dlq]["unacked"] if dlq in queues else 0
        if count:
            found.append({
                "key": f"dead_letters:{work}", "kind": "dead_letters", "queue": dlq, "for": work, "count": count,
                "title": f"{_many(count, 'message')} failed for good in {work}",
                "text": f"They wait in {dlq}. Each one's x-failure-reason header says why (RabbitMQ's management UI → "
                        f"Queues → {dlq})." + (" Failed emails can be sent again from the Email log." if work == "email.send" else ""),
            })
    for name in [CLICKS, *WORK]:
        marks = minute_marks(history, name, sample["at"])
        if growing(marks):
            what = "clicks waiting to be saved" if name == CLICKS else "messages waiting"
            found.append({
                "key": f"growing:{name}", "kind": "growing", "queue": name, "for": name, "count": marks[-1],
                "title": f"{LABELS.get(name, name)} kept growing for {config.HEALTH_GROWING_MINUTES} minutes",
                "text": f"{' → '.join(f'{mark:,}' for mark in marks)} {what}, one reading a minute. The workers aren't "
                        "keeping up, or none is running: see Consumers.",
            })
    return found


# ---------- 3. The worker's job: sample, keep, warn ----------


async def watch() -> None:
    """Every HEALTH_SAMPLE_SECONDS in the worker: one sample, kept for an hour, and FR-OPS2's warnings told."""
    if not await redis().set(SAMPLER_KEY, "1", nx=True, px=int(config.HEALTH_SAMPLE_SECONDS * 900)):
        return  # another worker sampled a moment ago
    sample = await collect()
    await store(sample)
    found = assess(sample, await history())
    await _remember(found)
    await tell(found)


async def _remember(found: list[dict]) -> None:
    """Since when each warning has been on, for the page."""
    before = await redis().hgetall(ACTIVE_KEY)
    active = {warning["key"]: before.get(warning["key"], str(time.time())) for warning in found}
    async with redis().pipeline(transaction=True) as pipe:
        pipe.delete(ACTIVE_KEY)
        if active:
            pipe.hset(ACTIVE_KEY, mapping=active)
        await pipe.execute()


async def tell(found: list[dict]) -> int:
    """Tells the operator company's admins about the warnings that just started. Returns how many it told."""
    quiet = config.HEALTH_QUIET_MINUTES * 60
    new = []
    for warning in found:
        key = TOLD_KEY + warning["key"]
        if await redis().expire(key, quiet):  # told already, and still on: stay quiet (the hour starts again)
            continue
        new.append(warning)
    if not new:
        return 0
    await _emit(new)  # if the database is down this raises, nothing is marked, and the next sample tries again
    for warning in new:
        await redis().set(TOLD_KEY + warning["key"], int(time.time()), ex=quiet)
    return len(new)


async def _emit(warnings: list[dict]) -> None:
    titles = "; ".join(warning["title"] for warning in warnings)
    if not config.OPS_COMPANY_DOMAIN:
        log.warning("System health: %s. Nobody to tell: OPS_COMPANY_DOMAIN isn't set", titles)
        return
    async with SessionLocal() as db:
        company_id, _ = await find_owner(db, "domain", config.OPS_COMPANY_DOMAIN)
        if company_id is None:
            log.warning("System health: %s. Nobody to tell: no company has the domain %s", titles, config.OPS_COMPANY_DOMAIN)
            return
        await use_context(db, company_id, None, SYSTEM)
        for warning in warnings:
            await outbox.emit(db, WARNING, company_id, {
                "actor_id": None, "actor_name": None, "target": f"queue:{warning['queue']}",  # Snip itself noticed
                **{field: warning[field] for field in ("kind", "queue", "count", "title", "text")},
            })
        await db.commit()
    log.warning("System health: %s. Told the admins of %s", titles, config.OPS_COMPANY_DOMAIN)


# ---------- 4. The page (GET /admin/system-health) ----------


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


def click_rates(sample: dict, history: list[dict]) -> tuple[float | None, float | None]:
    """Clicks in and saved per second: how far the topic's end and the writer's offset moved since an earlier
    sample (at most 2 minutes earlier). (None, None) without one."""
    now = sample.get("clicks")
    if now is None:
        return None, None
    for entry in history:
        gap = sample["at"] - entry["at"]
        if gap < 1 or not entry.get("clicks"):
            continue  # the same sample, or Kafka couldn't be asked then
        if gap > 120:
            break
        return (round(max(now["end"] - entry["clicks"]["end"], 0) / gap, 2),
                round(max(now["done"] - entry["clicks"]["done"], 0) / gap, 2))
    return None, None


def _state(depth: int | None, consumers: int | None, broker_state: str | None, warnings: list[dict]) -> dict:
    """One row's state: tone (warning / waiting / idle / ok / unknown) and words."""
    if depth is None:
        return {"tone": "unknown", "text": "Can't be read"}
    if warnings:
        return {"tone": "warning", "text": " · ".join(
            f"{_many(w['count'], 'dead letter')}" if w["kind"] == "dead_letters" else f"Growing for {config.HEALTH_GROWING_MINUTES} min"
            for w in warnings)}
    if broker_state not in (None, "running"):
        return {"tone": "warning", "text": f"RabbitMQ says {broker_state}"}
    if not consumers:
        return {"tone": "waiting", "text": "Waiting for a worker"} if depth else {"tone": "idle", "text": "No consumer"}
    return {"tone": "ok", "text": "OK"}


def _role(name: str) -> str:
    if name in DLQS:
        return "dead letters"
    if name in RETRIES:
        return "retry"
    if name in WAITS:
        return "wait"
    return "work" if name in WORK else "other"


async def page() -> dict:
    """Everything the System health page shows."""
    raw_latest, raw_history, since, beat = await asyncio.gather(
        redis().get(LATEST_KEY), redis().lrange(SAMPLES_KEY, 0, -1), redis().hgetall(ACTIVE_KEY), redis().exists(HEARTBEAT_KEY))
    kept = [json.loads(entry) for entry in raw_history]
    sample = json.loads(raw_latest) if raw_latest else None
    fresh = sample is not None and time.time() - sample["at"] <= 3 * config.HEALTH_SAMPLE_SECONDS
    if not fresh:
        sample = await collect()  # the worker isn't sampling: ask RabbitMQ and Kafka now
    warnings = assess(sample, kept)
    queues, clicks = sample["queues"], sample["clicks"]
    clicks_in, clicks_saved = click_rates(sample, kept)

    rows = [{
        "name": CLICKS, "label": LABELS[CLICKS], "broker": "kafka",
        "ready": None if clicks is None else clicks["behind"], "unacked": None,
        "consumers": None if clicks is None else clicks["consumers"], "in": clicks_in, "acked": clicks_saved,
        "retrying": None, "dead_letters": None,
        "state": _state(None if clicks is None else clicks["behind"], None if clicks is None else clicks["consumers"], None,
                        [w for w in warnings if w["for"] == CLICKS]),
    }]
    for queue in rabbit.QUEUES:
        info = (queues or {}).get(queue.name)
        dead = (queues or {}).get(queue.dlq)
        rows.append({
            "name": queue.name, "label": LABELS.get(queue.name, queue.name), "broker": "rabbitmq",
            "ready": info and info["ready"], "unacked": info and info["unacked"], "consumers": info and info["consumers"],
            "in": info and info["in"], "acked": info and info["acked"],
            "retrying": None if queues is None else sum(queues[name]["ready"] + queues[name]["unacked"]
                                                        for name in queue.retry_queues if name in queues),
            "dead_letters": None if dead is None else dead["ready"] + dead["unacked"],
            "state": _state(None if info is None else info["ready"] + info["unacked"], info and info["consumers"],
                            info and info["state"], [w for w in warnings if w["for"] == queue.name]),
        })
    every = [{"name": name, "role": _role(name), **info} for name, info in sorted((queues or {}).items())]
    rabbit_rows = list((queues or {}).values())
    return {
        "checked_at": _iso(sample["at"]), "fresh": fresh,
        "worker": "running" if beat else "not running",
        "rabbitmq": "active" if queues is not None else "not reachable",
        "kafka": "active" if clicks is not None else "not reachable",
        "totals": {
            "in": round(sum(q["in"] for q in rabbit_rows) + (clicks_in or 0), 2),
            "acked": round(sum(q["acked"] for q in rabbit_rows) + (clicks_saved or 0), 2),
            "consumers": sum(q["consumers"] for q in rabbit_rows) + (clicks["consumers"] if clicks else 0),
            "dead_letters": sum(q["ready"] + q["unacked"] for name, q in (queues or {}).items() if name in DLQS),
        },
        "warnings": [{**w, "since": _iso(float(since[w["key"]])) if w["key"] in since else _iso(sample["at"])} for w in warnings],
        "queues": rows, "all_queues": every,
        "chart": {"queue": CLICKS, "points": [[_iso(e["at"]), e["clicks"]["behind"]] for e in reversed(kept) if e.get("clicks")]},
        "sample_seconds": config.HEALTH_SAMPLE_SECONDS, "history_minutes": config.HEALTH_HISTORY_MINUTES,
        "growing_minutes": config.HEALTH_GROWING_MINUTES,
    }
