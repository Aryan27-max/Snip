"""The Module 4 lab's failure drills (PRD v1.2 section 19, AC24). While redirects keep coming, one piece is broken
on purpose, and the drill checks what the PRD expects. Each drill starts its own API (4 processes, as in run 4) and
worker on the throwaway setup; they reach Postgres and RabbitMQ through the lab's cut-off switches. Run through
loadtest/env.py, after `python loadtest/lab.py up` and `python loadtest/lab.py db`:

    .venv/bin/python loadtest/env.py MODE=redis SWITCHED=1 .venv/bin/python loadtest/drills.py <drill>

    postgres   Postgres down 60 s: cached redirects keep returning 302; clicks wait in the queue and arrive after
    rabbitmq   RabbitMQ down 60 s: redirects still 302; events wait in the outbox and go out after; a sign-in
               code asked for meanwhile is emailed directly
    kafka      the click broker down 60 s (the PRD's "local buffer" drill): redirects still 302; each API process
               keeps its clicks and sends them again after
    overflow   the same at 200 req/s with the old 1,000-click buffer: where it runs out (clicks past it are
               counted as lost)
    kill       kill -9 the click writer mid-batch, five times: what it hadn't acknowledged comes again; one row per click
    otp        a sign-in code during a 500-email blast: the code goes first (priority)
    mail       the mail server down 12 minutes: retries at +10 s, +1 m, +10 m; the first batch lands in
               email.send.dlq and Retry sends each once; a batch sent 6 minutes in gets through on its +10 m try

Each writes loadtest/results/module4/drill-<name>.json: what was done and when, every reading, the checks and the
verdict. loadtest/report4.py turns them into loadtest/module4.html. Nobody real gets an email: they all go to the
lab's own Mailpit (http://127.0.0.1:18025). The tests share the snip_test vhost: never run them during a drill.

Keep the computer awake (lid open, ideally on power) while a drill runs. If it sleeps, the drill stops, puts the lab
back as it was and says so: timings taken across a sleep mean nothing.

    .venv/bin/python loadtest/env.py MODE=redis .venv/bin/python loadtest/drills.py count-log run4-1000-users <api.log>

adds the lost and buffered clicks from an API log to a load run's result (/health's counters are per process).
"""

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import random
import re
import secrets
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT)]

import config  # noqa: E402
import lab  # noqa: E402  (loadtest/lab.py: the lab's Kafka, Mailpit and switches)
from services.admin import system_health  # noqa: E402
from services.messaging import kafka, rabbit  # noqa: E402
from services.notify import mailer  # noqa: E402
from services.auth.sessions import csrf_value  # noqa: E402

BASE = "http://127.0.0.1:8001"
OUT = HERE / "results" / "module4"
CODES = [f"load-{n:04}" for n in range(1, 1001)]  # seed.py's links; link ids 1–1000 in the same order
RIYA, MEERA, DEV = 1, 2, 3  # seed_people.py: the admin, the coordinator who owns the links, a member
EMAILS = {RIYA: "riya@sniptest.in", MEERA: "meera@sniptest.in", DEV: "dev@sniptest.in"}
MAILPIT = f"http://127.0.0.1:{lab.MAILPIT_WEB}"
GROUP, TOPIC = kafka.click_writer_group(), kafka.CLICKS.full_name


# ---------- the setup ----------


def owner_dsn() -> str:
    url = os.environ["MIGRATIONS_DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    assert "/snip_load" in url, "the drills only run against the throwaway snip_load database (loadtest/env.py)"
    return url


def check_setup() -> None:
    assert os.environ.get("REDIRECT_MODE") == "redis", "run through: loadtest/env.py MODE=redis SWITCHED=1"
    assert ":55432/" in os.environ["DATABASE_URL"] and ":55672/" in os.environ["RABBITMQ_URL"], \
        "the app must reach Postgres and RabbitMQ through the lab's switches: SWITCHED=1"
    assert os.environ["REDIS_URL"].endswith("/14") and os.environ["RABBITMQ_URL"].endswith("/snip_test")
    missing = [name for name, port in [("kafka", lab.KAFKA_PORT), ("mailpit", lab.MAILPIT_SMTP),
                                       ("postgres switch", lab.SWITCH_PORTS["postgres"]),
                                       ("rabbitmq switch", lab.SWITCH_PORTS["rabbitmq"])] if not lab.answers(port)]
    assert not missing, f"start the lab first (python loadtest/lab.py up): {', '.join(missing)} not answering"
    assert not lab.answers(8001), "something already listens on :8001: stop it first"


async def flush_redis() -> None:
    """The limiter's counters and the link cache (Redis DB 14, the throwaway one): every drill starts cold."""
    from redis.asyncio import Redis

    assert os.environ["REDIS_URL"].endswith("/14")
    r = Redis.from_url(os.environ["REDIS_URL"])
    await r.flushdb()
    await r.aclose()


class Stack:
    """The drill's own API (4 processes on :8001, like run 4) and worker. Their logs stay in the lab's temp folder."""

    def __init__(self, drill: str):
        self.api: subprocess.Popen | None = None
        self.worker: subprocess.Popen | None = None
        self.api_log, self.worker_log = lab.log_path(f"drill-{drill}-api"), lab.log_path(f"drill-{drill}-worker")
        for path in (self.api_log, self.worker_log):
            path.unlink(missing_ok=True)

    @staticmethod
    def _spawn(argv: list[str], log_path: Path) -> subprocess.Popen:
        # INFO: the API logs each request and every buffered resend; the worker every batch and email attempt.
        env = {**os.environ, "LOG_LEVEL": "INFO", "DB_POOL_SIZE": "5"}
        with open(log_path, "a") as log:
            return subprocess.Popen(argv, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, start_new_session=True)

    async def start_api(self) -> None:
        self.api = self._spawn([str(ROOT / ".venv/bin/uvicorn"), "main:app", "--host", "127.0.0.1", "--port", "8001",
                                "--workers", "4", "--no-proxy-headers", "--no-access-log", "--log-level", "warning"],
                               self.api_log)
        await until(api_ready, 60, "the drill's API didn't start")

    async def start_worker(self) -> None:
        self.worker = self._spawn([str(ROOT / ".venv/bin/python"), "-m", "worker"], self.worker_log)
        await until(worker_joined, 90, "the drill's worker didn't join the click writers' group")

    def kill_worker(self) -> None:
        """kill -9: the worker gets no chance to finish its batch, acknowledge it or leave the Kafka group."""
        os.kill(self.worker.pid, signal.SIGKILL)
        self.worker.wait()
        self.worker = None

    @staticmethod
    def _end(process: subprocess.Popen | None) -> None:
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def stop_worker(self) -> None:
        self._end(self.worker)
        self.worker = None

    def down(self) -> None:
        self.stop_worker()
        self._end(self.api)
        self.api = None
        lab.wait_for(8001, False, 20)


async def until(check, seconds: float, problem: str) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if await check():
            return
        await asyncio.sleep(0.5)
    raise RuntimeError(problem)


async def api_ready() -> bool:
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            health = (await client.get(f"{BASE}/health")).json()
        return health.get("status") == "ok" and health.get("kafka") == "active"
    except Exception:
        return False


async def worker_joined() -> bool:
    found = await soon(kafka.progress(GROUP, TOPIC), 5)
    return bool(found and found["consumers"] >= 1)


async def soon(work, seconds: float = 2.5):
    """The answer, or None if it fails or takes longer than `seconds` (a broken piece must not stall the readings)."""
    try:
        return await asyncio.wait_for(work, seconds)
    except Exception:
        return None


# ---------- what a drill reads ----------


async def mailpit_total() -> int:
    async with httpx.AsyncClient(timeout=2) as client:
        return (await client.get(f"{MAILPIT}/api/v1/messages", params={"limit": 1})).json()["total"]


async def mailpit_messages() -> list[dict]:
    """Every message in the lab's Mailpit: who it was to, its subject and when it arrived (never its body)."""
    found, start = [], 0
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            page = (await client.get(f"{MAILPIT}/api/v1/messages", params={"start": start, "limit": 500})).json()
            found += [{"to": [a["Address"] for a in m.get("To") or []], "subject": m.get("Subject"),
                       "created": m.get("Created")} for m in page["messages"]]
            start += len(page["messages"])
            if not page["messages"] or start >= page["total"]:
                return found


async def mailpit_clear() -> None:
    async with httpx.AsyncClient(timeout=10) as client:
        (await client.delete(f"{MAILPIT}/api/v1/messages")).raise_for_status()


class Reader:
    """What a drill reads, once a second, on direct connections (never through the switches): the clicks saved,
    the click queue in Kafka, the outbox, the audit log, RabbitMQ's queues and the lab's Mailpit."""

    def __init__(self, conn: asyncpg.Connection):
        self.conn = conn
        self.base: dict = {}

    async def mark(self) -> None:
        """The drill's starting point: only rows after it count."""
        for table in ("clicks", "audit_log", "outbox", "email_log"):
            self.base[table] = await self.conn.fetchval(f"SELECT coalesce(max(id), 0) FROM {table}")
        found = await kafka.progress(GROUP, TOPIC)
        self.base["kafka_done"] = found["done"] if found else None

    async def reading(self, start: float) -> dict:
        now = time.time()
        row = await self.conn.fetchrow(
            "SELECT (SELECT count(*) FROM clicks WHERE id > $1) AS clicks, "
            "(SELECT count(*) FROM outbox WHERE published_at IS NULL) AS outbox_waiting, "
            "(SELECT count(*) FROM audit_log WHERE id > $2) AS audit", self.base["clicks"], self.base["audit_log"])
        found, queues, mail = await asyncio.gather(soon(kafka.progress(GROUP, TOPIC)), soon(system_health.rabbit_queues()),
                                                   soon(mailpit_total()))
        return {"t": round(now - start, 1), **dict(row),
                "kafka_behind": found["behind"] if found else None, "kafka_done": found["done"] if found else None,
                "queues": {name: q["ready"] + q["unacked"] for name, q in (queues or {}).items() if q["ready"] + q["unacked"]}
                if queues is not None else None,
                "mailpit": mail}

    async def watch(self, start: float, stop_at: float, out: list, every: float = 1.0) -> None:
        while time.time() < stop_at:
            began = time.time()
            out.append(await self.reading(start))
            await asyncio.sleep(max(0.0, every - (time.time() - began)))

    async def settle(self, start: float, out: list, need_clicks: int | None = None, seconds: float = 240) -> dict:
        """Keeps reading after the traffic until the work has caught up: the click queue and the outbox are empty,
        and the saved clicks reached need_clicks (or stopped changing for 5 readings). Returns the last reading."""
        deadline, same, last = time.time() + seconds, 0, None
        while True:
            reading = await self.reading(start)
            out.append(reading)
            same = same + 1 if last and reading["clicks"] == last["clicks"] else 0
            enough = reading["clicks"] >= need_clicks if need_clicks is not None else same >= 5
            if (reading["kafka_behind"] == 0 and reading["outbox_waiting"] == 0 and enough) or time.time() > deadline:
                return reading
            last = reading
            await asyncio.sleep(1)

    async def saved(self) -> dict:
        """The clicks saved since the start: rows, and distinct event ids (equal means no click was saved twice)."""
        return dict(await self.conn.fetchrow("SELECT count(*) AS rows, count(DISTINCT event_id) AS event_ids FROM clicks "
                                             "WHERE id > $1", self.base["clicks"]))


# ---------- traffic ----------


def random_ip() -> str:
    return f"10.{random.randrange(256)}.{random.randrange(256)}.{random.randrange(1, 255)}"


async def visit(client: httpx.AsyncClient, start: float, answers: list) -> None:
    sent = time.time()
    try:
        status = (await client.get(f"/{random.choice(CODES)}", headers={"X-Forwarded-For": random_ip()})).status_code
    except httpx.HTTPError:
        status = 0  # no answer at all
    answers.append((round(sent - start, 3), round((time.time() - sent) * 1000, 2), status))


SKIPPED = Counter()  # sends traffic() skipped because it fell behind; save() writes the count into the result


async def traffic(rate: float, seconds: float, start: float, answers: list, *, own_connections: bool = False) -> None:
    """`rate` redirects a second, evenly paced, each from a different made-up visitor IP, to random links.

    By default the visits share the client's few keep-alive connections: like one visitor clicking many times,
    and the kernel hands each connection to one API process. With own_connections=True each visit opens its own
    connection, as separate visitors do, so the visits spread over the 4 API processes. The Kafka drills need
    that: each API process has its own click buffer (the first Kafka drill sent all its clicks to one of them).

    A send that is more than a second late is skipped, never sent in a catch-up burst. After a pause (a computer that
    was busy or asleep) a burst would hand the HTTP client thousands of requests at once, and its connection pool
    spends minutes to hours sorting them out: that is how a drill once froze for 2.5 hours with the lid closed."""
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=0 if own_connections else 200)
    async with httpx.AsyncClient(base_url=BASE, limits=limits, timeout=10.0) as client:
        running: set[asyncio.Task] = set()
        for i in range(int(rate * seconds)):
            wait = start + i / rate - time.time()
            if wait < -1:
                SKIPPED["sends"] += 1
                continue
            if wait > 0:
                await asyncio.sleep(wait)
            task = asyncio.create_task(visit(client, start, answers))
            running.add(task)
            task.add_done_callback(running.discard)
        if running:
            await asyncio.gather(*running)


async def warm_up() -> dict:
    """Every link once, so all 1,000 are in the Redis link cache (5 minutes) before anything is broken."""
    statuses: Counter = Counter()
    gate = asyncio.Semaphore(50)
    async with httpx.AsyncClient(base_url=BASE, timeout=10) as client:
        async def one(code: str) -> None:
            async with gate:
                statuses[str((await client.get(f"/{code}", headers={"X-Forwarded-For": random_ip()})).status_code)] += 1

        await asyncio.gather(*(one(code) for code in CODES))
    return dict(statuses)


async def at(start: float, second: float, what: str, action, marks: list) -> None:
    """Does `action` at `second` into the drill, and notes when it really happened."""
    await asyncio.sleep(max(0.0, start + second - time.time()))
    began = time.time()
    await action()
    marks.append({"what": what, "t": round(began - start, 2), "took_s": round(time.time() - began, 2)})
    print(f"  {began - start:7.1f} s  {what}", flush=True)


STARTED: set[asyncio.Future] = set()  # lab actions (stop, start, cut, restore) under way in a thread


def in_thread(function, *args):
    """lab.py's commands wait for the port to change: run them beside the traffic, not in its way. An action that
    has started runs to its end even if the drill fails meanwhile (a thread can't be stopped halfway), and the
    clean-up waits for it before it checks the lab, so it never misses a stop that was still under way."""
    async def run() -> None:
        action = asyncio.ensure_future(asyncio.to_thread(function, *args))
        STARTED.add(action)
        action.add_done_callback(STARTED.discard)
        await asyncio.shield(action)
    return run


async def together(*steps) -> None:
    """Runs a drill's steps side by side (traffic, readings, the outage and its end). If one fails, the others are
    cancelled before the error comes out, so a scheduled outage never starts after the drill has failed."""
    try:
        async with asyncio.TaskGroup() as group:
            for step in steps:
                group.create_task(step if asyncio.iscoroutine(step) else _finish(step))  # a task already started
    except BaseExceptionGroup as failed:
        raise failed.exceptions[0] from None


async def _finish(task: asyncio.Future):
    return await task  # cancelled with the group, it cancels the task too


async def sign_in(conn: asyncpg.Connection, user_id: int) -> dict:
    """A session for this made-up person, saved as a sign-in would save it, as the tests do (tests/helpers.py).
    Returns the headers a Snip page sends. The secret stays in this process: never printed, never written down."""
    secret = secrets.token_urlsafe(32)
    await conn.execute("INSERT INTO sessions(user_id, company_id, token_hash, signed_in_with, user_agent, expires_at) "
                       "VALUES ($1, (SELECT company_id FROM users WHERE id = $1), $2, 'code', 'loadtest/drills.py', "
                       "now() + interval '1 hour')", user_id, hashlib.sha256(secret.encode()).hexdigest())
    return {"Cookie": f"snip_session={secret}", "X-CSRF-Token": csrf_value(secret)}


async def ask_code(start: float, email: str, what: str, out: list) -> None:
    """Asks for a sign-in code, as the sign-in page does."""
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        sent = time.time()
        r = await client.post("/auth/code", json={"email": email})
        out.append({"what": what, "t": round(sent - start, 2), "to": email, "status": r.status_code,
                    "ms": round((time.time() - sent) * 1000)})


# ---------- the numbers ----------


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(len(values) * p / 100))], 1)


def window(answers: list, a: float, b: float) -> dict:
    part = [x for x in answers if a <= x[0] < b]
    ms = [x[1] for x in part]
    return {"from_s": round(a, 1), "to_s": round(b, 1), "requests": len(part),
            "statuses": dict(Counter(str(x[2]) for x in part)), "p50_ms": pct(ms, 50), "p95_ms": pct(ms, 95),
            "p99_ms": pct(ms, 99), "max_ms": round(max(ms), 1) if ms else None}


def per_second(answers: list) -> list:
    seconds: dict[int, list] = {}
    for t, ms, status in answers:
        seconds.setdefault(int(t), []).append((ms, status))
    return [{"second": s, "requests": len(v), "p95": pct([m for m, _ in v], 95), "max": round(max(m for m, _ in v), 1),
             "not_302": sum(1 for _, status in v if status != 302)} for s, v in sorted(seconds.items())]


LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \| (\w+)\s*\| (\S+) \| (.*)$")


def log_counts(path: Path, since: float | None = None, until_: float | None = None) -> dict:
    """What a log says happened, in counts (the log itself isn't copied): lost and resent clicks, emails sent
    directly, batches saved, errors."""
    counts: Counter = Counter()
    if not path.exists():
        return {}
    for line in path.read_text(errors="replace").splitlines():
        found = LOG_LINE.match(line)
        if not found:
            continue
        stamp = time.mktime(time.strptime(found[1], "%Y-%m-%d %H:%M:%S"))
        if (since and stamp < since - 1) or (until_ and stamp > until_ + 1):
            continue
        level, message = found[2].lower(), found[4]
        counts[level] += 1
        if found[3].startswith("aiokafka"):
            counts["aiokafka_lines"] += 1  # its own reconnect lines (finding 6)
        if message.startswith("Kafka didn't take a click"):
            counts["kafka_sends_failed"] += 1
        elif message.startswith("Click buffer full"):
            counts["clicks_lost"] += 1
        elif sent := re.match(r"Sent (\d+) buffered click", message):
            counts["buffered_clicks_resent"] += int(sent[1])
            counts["buffer_flushes"] += 1
        elif message.startswith("RabbitMQ didn't take the"):
            counts["emails_sent_directly"] += 1
        elif batch := re.match(r"Saved a batch of (\d+) click", message):
            counts["clicks_read_by_worker"] += int(batch[1])
            counts["batches_saved"] += 1
        elif message.startswith("Kafka refused this producer's numbering"):
            counts["kafka_producers_replaced"] += 1
        elif message.startswith("Couldn't look up link code"):
            counts["link_lookups_failed"] += 1
        elif "failed for good" in message:
            counts["emails_failed_for_good"] += 1
        elif message.startswith("Email ") and " sent to " in message:
            counts["emails_sent"] += 1
    return dict(counts)


def check(checks: list, what: str, ok: bool, seen: str) -> None:
    checks.append({"check": what, "ok": bool(ok), "seen": seen})
    print(f"  {'PASS' if ok else 'FAIL'}  {what}: {seen}", flush=True)


def save(result: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    result["skipped_sends"] = SKIPPED["sends"]  # 0 unless the drill's computer fell behind (see traffic)
    result["verdict"] = "pass" if all(c["ok"] for c in result["checks"]) else "fail"
    path = OUT / f"drill-{result['drill']}.json"
    path.write_text(json.dumps(result, indent=1))
    print(f"{result['drill']}: {result['verdict'].upper()} → {path.relative_to(ROOT)}", flush=True)


def first_after(readings: list, t: float, test) -> dict | None:
    return next((r for r in readings if r["t"] > t and test(r)), None)


def caught_up(readings: list, down: float, up: float) -> float | None:
    """Seconds from the restore until the click queue was back to its usual level from before the outage. With
    redirects still coming, a few clicks are always on their way (about 0.1 s worth), so "empty" isn't 0."""
    usual = max((r["kafka_behind"] for r in readings if 3 <= r["t"] < down and r["kafka_behind"] is not None), default=0)
    back = first_after(readings, up, lambda r: r["kafka_behind"] is not None and r["kafka_behind"] <= usual + 5)
    return round(back["t"] - up, 1) if back else None


def statuses_text(counts: dict) -> str:
    return ", ".join(f"{n:,} × {status if status != '0' else 'no answer'}" for status, n in sorted(counts.items()))


@contextlib.asynccontextmanager
async def drill_stack(name: str, worker: bool = True):
    """The drill's API (and worker), a Reader, and on the way out: everything put back as it was."""
    check_setup()
    await flush_redis()
    conn = await asyncpg.connect(owner_dsn())
    stack, reader = Stack(name), Reader(conn)
    try:
        await stack.start_api()
        if worker:
            await stack.start_worker()
        await reader.mark()
        yield stack, reader
    finally:
        stack.down()
        if STARTED:
            await asyncio.wait(set(STARTED))  # a lab action still under way finishes before the lab is checked
        for service, port in lab.SWITCH_PORTS.items():  # never leave a switch cut or slow, or a lab service stopped
            if not lab.answers(port) or lab.is_slow(service):
                lab.cut(service, restore=True)
        for service, port in (("kafka", lab.KAFKA_PORT), ("mailpit", lab.MAILPIT_SMTP)):
            if not lab.answers(port):
                lab.start(service)
        await conn.close()
        await rabbit.close_rabbit()


def outage_result(drill: str, how: str, expected: str, rate: float, seconds: float, answers: list, marks: list,
                  readings: list, stack: Stack, start: float) -> dict:
    down, up = marks[0]["t"], marks[1]["t"]
    return {"drill": drill, "how": how, "expected": expected, "rate": rate, "seconds": seconds,
            "started_at": start, "marks": marks,
            "windows": {"before": window(answers, 0, down), "during": window(answers, down, up),
                        "after": window(answers, up, seconds + 30)},
            "timeline": per_second(answers), "readings": readings,
            "logs": {"api": log_counts(stack.api_log, start), "worker": log_counts(stack.worker_log, start)}}


# ---------- the drills ----------


async def drill_postgres() -> None:
    rate, seconds, down, up = 200, 150, 30, 90
    async with drill_stack("postgres") as (stack, reader):
        warm = await warm_up()
        await reader.settle(time.time(), [], need_clicks=warm.get("302", 0))
        start = time.time() + 1
        answers, readings, marks = [], [], []
        print(f"postgres: {rate} redirects a second for {seconds} s; Postgres cut from {down} s to {up} s", flush=True)
        await together(traffic(rate, seconds, start, answers), reader.watch(start, start + seconds, readings),
                             at(start, down, "Postgres cut (every connection dropped, new ones refused)",
                                in_thread(lab.cut, "postgres"), marks),
                             at(start, up, "Postgres restored", in_thread(lab.cut, "postgres", True), marks))
        ok = warm.get("302", 0) + sum(1 for a in answers if a[2] == 302)
        await reader.settle(start, readings, need_clicks=ok)
        saved = await reader.saved()
        result = outage_result(
            "postgres", "Cut the switch in front of Postgres for 60 s (what `docker compose stop db` does to the app: "
            "every open connection drops, new ones are refused) while 200 redirects a second come in, to all 1,000 links "
            "(each one visited once beforehand, so it's in the Redis link cache).",
            "Cached redirects keep returning 302; clicks wait in the queue and arrive after the restart.",
            rate, seconds, answers, marks, readings, stack, start)
        result["warm_up"] = warm
        down, up = marks[0]["t"], marks[1]["t"]
        checks = result["checks"] = []
        during = result["windows"]["during"]
        not_302 = sum(1 for a in answers if a[2] != 302)
        check(checks, "Every redirect returned 302, also while Postgres was down", not_302 == 0,
              f"{len(answers):,} redirects ({during['requests']:,} during the outage): {statuses_text(dict(Counter(str(a[2]) for a in answers)))}; "
              f"p95 {result['windows']['before']['p95_ms']} ms before, {during['p95_ms']} ms during")
        cut_readings = [r for r in readings if down + 3 <= r["t"] <= up - 1]
        peak = max((r["kafka_behind"] or 0) for r in readings)
        grew = cut_readings[-1]["clicks"] - cut_readings[0]["clicks"] if cut_readings else None
        check(checks, "Clicks waited in the queue while Postgres was down", grew == 0 and peak > 0,
              f"clicks saved stayed at {cut_readings[0]['clicks']:,} from {down + 3:.0f} s to {up - 1:.0f} s; "
              f"the click queue rose to {peak:,}")
        back = caught_up(readings, down, up)
        check(checks, "Every click arrived after the restart, each once",
              saved["rows"] == ok and saved["event_ids"] == saved["rows"],
              f"{saved['rows']:,} rows for {ok:,} redirects (warm-up included), {saved['event_ids']:,} distinct event ids; "
              f"the queue was back to its usual level {back:g} s after the restore")
        result["saved"], result["caught_up_after_s"] = saved, back
        save(result)


async def edit_links(start: float, every: float, stop_at: float, headers: dict, out: list) -> None:
    """Meera edits one of her links every `every` seconds, as the links page does (each edit emits link.updated).
    Each title is new (it has the time in it): an edit that changes nothing emits no event."""
    async with httpx.AsyncClient(base_url=BASE, timeout=15) as client:
        n = 0
        while (when := start + 2 + n * every) < stop_at:
            await asyncio.sleep(max(0.0, when - time.time()))
            n += 1
            sent = time.time()
            title = f"Drill edit {n} at {time.strftime('%H:%M:%S')}"
            r = await client.patch(f"/links/{n}", json={"title": title}, headers=headers)
            out.append({"t": round(sent - start, 2), "link": n, "status": r.status_code,
                        "ms": round((time.time() - sent) * 1000)})


async def drill_rabbitmq() -> None:
    rate, seconds, down, up = 200, 150, 30, 90
    async with drill_stack("rabbitmq") as (stack, reader):
        meera = await sign_in(reader.conn, MEERA)
        await mailpit_clear()
        start = time.time() + 1
        answers, readings, marks, edits, codes = [], [], [], [], []
        print(f"rabbitmq: {rate} redirects a second for {seconds} s, a link edit every 5 s; RabbitMQ cut from {down} s "
              f"to {up} s", flush=True)
        await together(traffic(rate, seconds, start, answers), reader.watch(start, start + seconds, readings),
                             edit_links(start, 5, start + seconds, meera, edits),
                             at(start, down, "RabbitMQ cut (every connection dropped, new ones refused)",
                                in_thread(lab.cut, "rabbitmq"), marks),
                             at(start, up, "RabbitMQ restored", in_thread(lab.cut, "rabbitmq", True), marks),
                             at(start, 45, "Dev asks for a sign-in code (RabbitMQ is down)",
                                lambda: ask_code(start, EMAILS[DEV], "during the outage", codes), []),
                             at(start, 120, "Meera asks for a sign-in code (RabbitMQ is back)",
                                lambda: ask_code(start, EMAILS[MEERA], "after the restore", codes), []))
        await reader.settle(start, readings)
        await asyncio.sleep(3)  # the last code's email
        result = outage_result(
            "rabbitmq", "Cut the switch in front of RabbitMQ for 60 s (what `docker compose stop rabbitmq` does to the "
            "app) while 200 redirects a second come in. Meanwhile a coordinator edits a link every 5 seconds (each edit "
            "saves a link.updated event in the outbox, with the change), and two people ask for a sign-in code: one "
            "during the outage, one after it.",
            "Redirects still 302 (RabbitMQ isn't on the redirect path). Events wait in the outbox, the app's local buffer "
            "for RabbitMQ, and are published after the restore, each reaching the audit log once. A sign-in code asked "
            "for during the outage is emailed directly.",
            rate, seconds, answers, marks, readings, stack, start)
        down, up = marks[0]["t"], marks[1]["t"]
        result["edits"], result["codes"] = edits, codes
        checks = result["checks"] = []
        not_302 = sum(1 for a in answers if a[2] != 302)
        check(checks, "Every redirect returned 302, also while RabbitMQ was down", not_302 == 0,
              f"{len(answers):,} redirects: {statuses_text(dict(Counter(str(a[2]) for a in answers)))}; p95 "
              f"{result['windows']['before']['p95_ms']} ms before, {result['windows']['during']['p95_ms']} ms during")
        in_outage = [e for e in edits if down <= e["t"] < up]
        waited = max((r["outbox_waiting"] for r in readings if down <= r["t"] <= up), default=0)
        check(checks, "Edits kept working; their events waited in the outbox while RabbitMQ was down",
              all(e["status"] == 200 for e in edits) and waited >= len(in_outage) > 0,
              f"{sum(e['status'] == 200 for e in edits)} of {len(edits)} edits saved ({len(in_outage)} during the outage); "
              f"up to {waited} events waited in the outbox")
        events = await reader.conn.fetchrow(
            "SELECT count(*) AS emitted, count(published_at) AS published FROM outbox WHERE id > $1 AND exchange = 'snip.events'",
            reader.base["outbox"])
        audited = await reader.conn.fetchrow(
            "SELECT count(*) AS rows, count(DISTINCT a.event_id) AS events FROM audit_log a JOIN outbox o ON o.event_id = a.event_id "
            "WHERE o.id > $1 AND o.exchange = 'snip.events'", reader.base["outbox"])
        empty = first_after(readings, up, lambda r: r["outbox_waiting"] == 0)
        check(checks, "After the restore every event was published and reached the audit log once",
              events["published"] == events["emitted"] == audited["rows"] == audited["events"],
              f"{events['emitted']} events saved, {events['published']} published, {audited['rows']} audit rows; the outbox "
              f"was empty {empty['t'] - up:.0f} s after the restore" if empty else "the outbox never emptied")
        mail = await mailpit_messages()
        to = Counter(address for m in mail for address in m["to"])
        during, after = (next((c for c in codes if c["what"] == w), {}) for w in ("during the outage", "after the restore"))
        direct = result["logs"]["api"].get("emails_sent_directly", 0)
        check(checks, "A sign-in code asked for during the outage was emailed directly",
              during.get("status") == 200 and to[EMAILS[DEV]] == 1 and direct >= 1,
              f"answered {during.get('status')} in {during.get('ms')} ms; {to[EMAILS[DEV]]} email reached Dev; the API "
              f"logged {direct} email(s) sent directly")
        queued = await reader.conn.fetchval("SELECT count(*) FROM email_log WHERE id > $1 AND recipient = $2 AND status = 'sent'",
                                            reader.base["email_log"], EMAILS[MEERA])
        check(checks, "After the restore, emails went through the queue again",
              after.get("status") == 200 and queued == 1 and to[EMAILS[MEERA]] == 1,
              f"answered {after.get('status')} in {after.get('ms')} ms; email_log has {queued} sent row for Meera; "
              f"{to[EMAILS[MEERA]]} email reached her")
        result["events"], result["audited"] = dict(events), dict(audited)
        save(result)


async def kafka_outage(drill: str, rate: float, seconds: float, down: float, up: float) -> None:
    async with drill_stack(drill) as (stack, reader):
        warm = await warm_up()
        await reader.settle(time.time(), [], need_clicks=warm.get("302", 0))
        start = time.time() + 1
        answers, readings, marks = [], [], []
        print(f"{drill}: {rate} redirects a second for {seconds} s; the lab's Kafka stopped from {down} s to {up} s",
              flush=True)
        await together(traffic(rate, seconds, start, answers, own_connections=True),
                             reader.watch(start, start + seconds, readings),
                             at(start, down, "Kafka stopped", in_thread(lab.stop, "kafka"), marks),
                             at(start, up, "Kafka started again", in_thread(lab.start, "kafka"), marks))
        ok = warm.get("302", 0) + sum(1 for a in answers if a[2] == 302)
        await asyncio.sleep(5)  # the API's buffers flush every second; give the last ones time
        await reader.settle(start, readings)
        saved = await reader.saved()
        buffer = int(os.environ.get("CLICK_BUFFER_SIZE", config.CLICK_BUFFER_SIZE))  # what the drill's API got
        result = outage_result(
            drill, f"Stop the lab's Kafka broker (SIGTERM, as `docker compose stop` would) for 60 s while {rate:g} "
            "redirects a second come in, each on its own connection as separate visitors' are (so they spread over "
            "the 4 API processes, each with its own buffer). Kafka is what our clicks go through (the PRD's design "
            "sent them through RabbitMQ): this is the drill for the local buffer.",
            "Redirects still 302; the local buffer fills and is re-published." if drill == "kafka" else
            f"Redirects still 302. Each API process keeps at most {buffer:,} clicks: past that a click is counted "
            "as lost and logged (FR-MQ4), never silently dropped.",
            rate, seconds, answers, marks, readings, stack, start)
        result["warm_up"], result["saved"], result["buffer_per_process"], result["api_processes"] = warm, saved, buffer, 4
        result["api_log_mb"] = round(stack.api_log.stat().st_size / 1e6, 1)
        # Each flush's size, in order: one per API process that had clicks buffered (how the visits spread out).
        result["flushes"] = [int(n) for n in re.findall(r"Sent (\d+) buffered click", stack.api_log.read_text(errors="replace"))]
        down, up = marks[0]["t"], marks[1]["t"]
        checks = result["checks"] = []
        api, during = result["logs"]["api"], result["windows"]["during"]
        not_302 = sum(1 for a in answers if a[2] != 302)
        check(checks, "Every redirect returned 302, also while Kafka was down", not_302 == 0,
              f"{len(answers):,} redirects: {statuses_text(dict(Counter(str(a[2]) for a in answers)))}; during the outage "
              f"p95 {during['p95_ms']} ms, p99 {during['p99_ms']} ms, slowest {during['max_ms']} ms "
              f"(before: p95 {result['windows']['before']['p95_ms']} ms)")
        lost, resent = api.get("clicks_lost", 0), api.get("buffered_clicks_resent", 0)
        if drill == "kafka":
            check(checks, "The API processes kept the clicks and sent them again after",
                  resent >= during["requests"] * 0.9 and api.get("kafka_sends_failed", 0) >= 1,
                  f"{api.get('kafka_sends_failed', 0)} failed sends logged, then {resent:,} buffered clicks re-sent "
                  f"in {api.get('buffer_flushes', 0)} flushes, for {during['requests']:,} redirects during the outage")
            check(checks, "Redirects didn't wait on the stopped Kafka", during["p95_ms"] < 50,
                  f"p95 {during['p95_ms']} ms during the outage, {result['windows']['before']['p95_ms']} ms before (it was "
                  "202 ms during the outage before Phase 25: the buffer's resend let every redirect wait on Kafka)")
            check(checks, "aiokafka didn't flood the log", api.get("aiokafka_lines", 0) < 1_000,
                  f"{api.get('aiokafka_lines', 0):,} aiokafka lines, the API's whole log {result['api_log_mb']} MB (before "
                  "Phase 25: 1.6 million lines, 142 MB in under 3 minutes)")
            back = caught_up(readings, down, up)
            result["caught_up_after_s"] = back
            check(checks, "No click was lost: each one saved once",
                  lost == 0 and saved["rows"] == ok and saved["event_ids"] == saved["rows"],
                  f"{saved['rows']:,} rows for {ok:,} redirects (the {warm.get('302', 0):,} that warmed the cache first "
                  f"included), {saved['event_ids']:,} distinct event ids, {lost} logged "
                  f"as lost; the queue was back to its usual level {back} s after Kafka came back")
        else:
            check(checks, "Clicks past the buffers were counted as lost and logged, none silently",
                  lost > 0 and saved["rows"] + lost == ok and saved["event_ids"] == saved["rows"],
                  f"{during['requests']:,} redirects during the outage; {resent:,} clicks kept and re-sent "
                  f"({4 * buffer:,} fit: {buffer:,} in each of 4 API processes), {lost:,} logged as lost; "
                  f"{saved['rows']:,} saved + {lost:,} lost = {saved['rows'] + lost:,} of {ok:,} redirects (the "
                  f"{warm.get('302', 0):,} that warmed the cache first included)")
        save(result)


async def drill_kafka() -> None:
    await kafka_outage("kafka", rate=40, seconds=150, down=30, up=90)  # 2,400 clicks: they fit in the buffers


async def drill_overflow() -> None:
    # 12,000 clicks. Each API process now keeps up to 20,000 (Phase 25), which would hold them all, so this drill
    # gives its API the old 1,000 a process (4,000 places) to see the limit at work: counted and logged (FR-MQ4).
    os.environ["CLICK_BUFFER_SIZE"] = "1000"
    await kafka_outage("overflow", rate=200, seconds=120, down=20, up=80)


class KafkaTold:
    """How many clicks the click writer has told Kafka it saved (its group's committed offsets, counted as
    kafka.progress counts them). Opened once for the kill drill, so that a look takes a few milliseconds."""

    async def open(self) -> "KafkaTold":
        from aiokafka import AIOKafkaConsumer, TopicPartition
        from aiokafka.admin import AIOKafkaAdminClient

        import config

        self.admin = AIOKafkaAdminClient(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS)
        self.offsets = AIOKafkaConsumer(bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS, enable_auto_commit=False)
        await self.admin.start()
        await self.offsets.start()
        [described] = await self.admin.describe_topics([TOPIC])
        self.partitions = [TopicPartition(TOPIC, p["partition"]) for p in described["partitions"]]
        self.starts = await self.offsets.beginning_offsets(self.partitions)  # for a partition never committed
        return self

    async def total(self) -> int:
        committed = await self.admin.list_consumer_group_offsets(GROUP, partitions=self.partitions)
        return sum(committed[tp].offset if tp in committed and committed[tp].offset >= 0 else self.starts[tp]
                   for tp in self.partitions)

    async def close(self) -> None:
        await self.offsets.stop()
        await self.admin.close()


async def kill_between_save_and_ack(stack: Stack, reader: Reader, told: KafkaTold, done0: int,
                                    give_up_s: float = 60) -> dict:
    """kill -9 the worker in the moment this drill is about: it has saved a batch in Postgres but not yet told Kafka.
    At full speed that moment lasts a fraction of a millisecond (the worker tells Kafka as soon as Postgres
    answers), so a kill timed from outside almost never lands in it: the first runs of this drill, killing at
    random moments and then freezing the worker at random moments to look, never once did. So:
      1. wait for a moment when Postgres and Kafka agree: nothing is saved and unacknowledged anywhere. After a
         kill, that's once the next run has read the killed run's batch again (and saved it once more, a no-op);
      2. slow the database's replies (the lab's switch holds each one 250 ms, as over a slow network): a batch is
         then saved a quarter of a second before the worker hears back and tells Kafka;
      3. kill the worker as soon as Postgres is ahead of Kafka: that's a batch this run saved and hasn't told.
    Killed anyway after `give_up_s`; what it returns says whether each step happened, for the drill's check."""

    async def gap() -> int | None:
        """Saved minus acknowledged at one moment, or None if Kafka moved while Postgres was read (look again)."""
        before = await told.total()
        saved = await reader.conn.fetchval("SELECT count(*) FROM clicks WHERE id > $1", reader.base["clicks"])
        after = await told.total()
        return saved - (after - done0) if before == after else None

    deadline = time.time() + give_up_s
    while not (clean := await gap() == 0) and time.time() < deadline:  # 1.
        await asyncio.sleep(0.005)
    await in_thread(lab.slow, "postgres")()  # 2.
    began = time.time()
    try:
        while not (caught := (await gap() or 0) > 0) and time.time() < deadline:  # 3.
            await asyncio.sleep(0.005)
        killed = time.time()
        stack.kill_worker()
        return {"killed": killed, "clean_before": clean, "caught": caught, "watched_s": round(killed - began, 2)}
    finally:
        await in_thread(lab.cut, "postgres", True)()  # full speed again, for the next run of the worker


async def drill_kill() -> None:
    rate, seconds, kills = 400, 40, (2_000, 4_000, 6_000, 8_000, 10_000)
    async with drill_stack("kill", worker=False) as (stack, reader):
        start = time.time() + 1
        answers, readings = [], []
        print(f"kill: {rate} redirects a second for {seconds} s with no worker running, so clicks pile up in Kafka; "
              f"then the worker is started and killed (kill -9) at {', '.join(f'{k:,}' for k in kills)} clicks saved",
              flush=True)
        await together(traffic(rate, seconds, start, answers), reader.watch(start, start + seconds, readings))
        ok = sum(1 for a in answers if a[2] == 302)
        await asyncio.sleep(3)
        readings.append(await reader.reading(start))
        backlog = readings[-1]["kafka_behind"]
        done0 = reader.base["kafka_done"]
        marks = []
        told = await KafkaTold().open()
        try:
            for n, threshold in enumerate(kills, 1):
                began = time.time()
                await stack.start_worker()
                joined = time.time()
                while (await reader.saved())["rows"] < threshold:
                    await asyncio.sleep(0.05)
                kill = await kill_between_save_and_ack(stack, reader, told, done0)
                killed = kill["killed"]
                await asyncio.sleep(1.5)  # nothing moves now: what's saved and what's acknowledged, as the kill left them
                saved = (await reader.saved())["rows"]
                found = await kafka.progress(GROUP, TOPIC)
                acknowledged = found["done"] - done0
                marks.append({"kill": n, "t": round(killed - start, 2), "worker_started_s": round(began - start, 2),
                              "joined_after_s": round(joined - began, 1), "saved": saved, "acknowledged": acknowledged,
                              "saved_not_acknowledged": saved - acknowledged, "waiting": found["behind"], "clean_before": kill["clean_before"],
                              "caught": kill["caught"], "watched_s": kill["watched_s"]})
                print(f"  kill -9 #{n} at {killed - start:6.1f} s: {saved:,} saved, {acknowledged:,} acknowledged "
                      f"({saved - acknowledged} saved but not acknowledged: they come again)", flush=True)
        finally:
            await told.close()
        await stack.start_worker()
        last = await reader.settle(start, readings, need_clicks=ok)
        saved = await reader.saved()
        result = {
            "drill": "kill", "how": f"With no worker running, {rate} redirects a second for {seconds} s pile {backlog:,} "
            "clicks up in Kafka. Then the worker (the click writer) is started and killed with kill -9 while it saves "
            f"batches of 200, five times, once it has saved {kills[0]:,}, {kills[1]:,} … clicks; the sixth run is left "
            "to finish. Each kill lands after a batch is saved in Postgres and before Kafka is told. At full speed that "
            "lasts a fraction of a millisecond, so before each kill the drill waits until Postgres and Kafka agree "
            "(after a kill, that's once the next run has read the killed run's batch again), then the lab's switch "
            "holds every database reply 250 ms (as over a slow network): the drill sees Postgres ahead of Kafka and "
            "kills the worker right then, before it hears back.",
            "expected": "Unacked batch is redelivered; exactly one row per click.",
            "rate": rate, "seconds": seconds, "started_at": start, "backlog": backlog, "kills": marks,
            "windows": {"all": window(answers, 0, seconds + 30)}, "timeline": per_second(answers), "readings": readings,
            "logs": {"api": log_counts(stack.api_log, start), "worker": log_counts(stack.worker_log, start)},
            "saved": saved}
        checks = result["checks"] = []
        again = sum(m["saved_not_acknowledged"] for m in marks)
        check(checks, "Each kill came after a batch was saved and before Kafka was told",
              all(m["clean_before"] and m["caught"] and m["saved_not_acknowledged"] > 0 for m in marks),
              f"{len(marks)} kills; at each one {', '.join(str(m['saved_not_acknowledged']) for m in marks)} clicks were "
              f"saved but not acknowledged ({again} in all). Before each, Postgres and Kafka agreed "
              f"({sum(m['clean_before'] for m in marks)} of {len(marks)}: the run before's batch had been read again), "
              f"and each batch was caught within {max(m['watched_s'] for m in marks)} s of the replies slowing")
        check(checks, "The next run read that batch again, and no click was saved twice or missed",
              saved["rows"] == ok and saved["event_ids"] == saved["rows"] and last["kafka_behind"] == 0,
              f"{saved['rows']:,} rows for {ok:,} redirects, {saved['event_ids']:,} distinct event ids; Kafka had "
              f"{last['kafka_behind']} clicks left to save at the end")
        save(result)


async def blast(user, count: int) -> float:
    """Queues `count` digest emails (bulk, priority 1) to this person, as fast as RabbitMQ confirms them."""
    began = time.time()
    for n in range(count):
        await mailer.send_digest_email(user, f"drill week {n + 1}", [("load-0001", 12), ("load-0002", 7)])
    return time.time() - began


async def otp_round(stack: Stack, reader: Reader, variant: str, asker: int) -> dict:
    """One blast of 500 digests to Dev, then a sign-in code for `asker`. Returns when each email went out."""
    await mailpit_clear()
    base = await reader.conn.fetchval("SELECT coalesce(max(id), 0) FROM email_log")
    dev = SimpleNamespace(id=DEV, email=EMAILS[DEV], full_name="Dev Mehta", company_id=1,
                          company=SimpleNamespace(name="Snip Test Co"))
    if variant == "queued":
        stack.stop_worker()
    start = time.time()
    took = await blast(dev, 500)
    codes = []
    await ask_code(start, EMAILS[asker], "after the blast", codes)
    if variant == "queued":
        await stack.start_worker()
    deadline = time.time() + 180
    while time.time() < deadline:
        sent = await reader.conn.fetchval("SELECT count(*) FROM email_log WHERE id > $1 AND status = 'sent'", base)
        if sent >= 501:
            break
        await asyncio.sleep(0.5)
    rows = await reader.conn.fetch("SELECT template, recipient, sent_at FROM email_log WHERE id > $1 AND status = 'sent' "
                                   "ORDER BY sent_at, id", base)
    order = [r["template"] for r in rows]
    asked_at = start + codes[0]["t"] + codes[0]["ms"] / 1000  # the code's email was queued by then
    # Digests sent before the code's email was queued. Counted from the moment the code was asked for instead (the
    # first run did), the digests sent while the request ran (62 ms: about 8) looked as if they had jumped the code.
    before = sum(1 for r in rows if r["template"] == "digest" and r["sent_at"].timestamp() < asked_at)
    otp = next((r for r in rows if r["template"] == "otp"), None)
    return {"variant": variant, "blast_queued_in_s": round(took, 2), "code": codes[0],
            "emails_sent": len(rows), "otp_position": order.index("otp") + 1 if "otp" in order else None,
            "digests_sent_before_the_code_was_queued": before,
            "otp_sent_after_s": round(otp["sent_at"].timestamp() - asked_at, 2) if otp else None,
            "blast_finished_after_s": round(rows[-1]["sent_at"].timestamp() - start, 2) if rows else None,
            "mailpit": Counter(a for m in await mailpit_messages() for a in m["to"])}


async def drill_otp() -> None:
    async with drill_stack("otp") as (stack, reader):
        print("otp: 500 digest emails queued, then a sign-in code asked for: once with the worker sending, once "
              "with the worker stopped until both are queued", flush=True)
        live = await otp_round(stack, reader, "live", MEERA)
        print(f"  live: the code was email {live['otp_position']} of {live['emails_sent']}", flush=True)
        queued = await otp_round(stack, reader, "queued", DEV)
        print(f"  queued: the code was email {queued['otp_position']} of {queued['emails_sent']}", flush=True)
        result = {
            "drill": "otp", "how": "Queue 500 digest emails (bulk mail, priority 1) as fast as RabbitMQ takes them, then "
            "ask for a sign-in code (priority 9). Twice: with the worker sending all along, and with the worker "
            "stopped until both are queued (then everything waits in email.send together).",
            "expected": "OTP email delivered first (priority).", "started_at": time.time(),
            "rounds": [live, queued], "logs": {"api": log_counts(stack.api_log), "worker": log_counts(stack.worker_log)}}
        for r in result["rounds"]:
            r["mailpit"] = dict(r["mailpit"])
        checks = result["checks"] = []
        before = live["digests_sent_before_the_code_was_queued"]
        # The worker holds one email at a time (EMAIL_PREFETCH 1): at most that digest goes between, then the code.
        jumped = live["otp_position"] is not None and live["otp_position"] <= before + 2
        check(checks, "With the worker sending, the code jumped every digest still waiting", jumped,
              f"{before} digests had gone when the code's email was queued (its request answered in "
              f"{live['code']['ms']} ms), {500 - before} were waiting; the code was email {live['otp_position']} of "
              f"{live['emails_sent']}, sent {live['otp_sent_after_s']} s after it was queued (the blast took "
              f"{live['blast_finished_after_s']} s)")
        check(checks, "With everything waiting together, the code went first",
              queued["otp_position"] == 1 and queued["emails_sent"] == 501,
              f"the code was email {queued['otp_position']} of {queued['emails_sent']}, sent {queued['otp_sent_after_s']} s "
              f"after it was asked (the worker was started then); the 500 digests finished "
              f"{queued['blast_finished_after_s']} s after the blast began")
        save(result)


async def invite(client: httpx.AsyncClient, headers: dict, batch: str, n: int, start: float, out: list) -> None:
    # The drill's start time in each address: an address can be invited only once (409 EMAIL_TAKEN after that).
    email = f"drill-{batch.lower()}{n:02}-{time.strftime('%H%M', time.localtime(start))}@sniptest.in"
    sent = time.time()
    r = await client.post("/invites", json={"full_name": f"Drill Invite {batch}{n}", "email": email, "role": "viewer",
                                            "expires_hours": 48}, headers=headers)
    out.append({"batch": batch, "to": email, "t": round(sent - start, 2), "status": r.status_code})


async def drill_mail() -> None:
    b_at, up_at, retry_at, give_up = 360, 720, 750, 1140
    async with drill_stack("mail") as (stack, reader):
        riya = await sign_in(reader.conn, RIYA)
        await mailpit_clear()
        start = time.time() + 1
        invites, readings, marks, history, seen = [], [], [], {}, {}
        retried: dict = {}
        print("mail: the lab's Mailpit stopped for 12 minutes; 10 invites at 0 s, 10 more at 6 min; Mailpit back at "
              "12 min; Retry pressed at 12.5 min", flush=True)

        async def batch(name: str) -> None:
            async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
                for n in range(1, 11):
                    await invite(client, riya, name, n, start, invites)

        async def retry() -> None:
            async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
                r = await client.post("/admin/emails/retry-failed", headers=riya)
                retried.update({"status": r.status_code, **r.json()})

        async def follow() -> None:
            """Every email's attempts, from email_log, as they happen (updated_at is the attempt's own time). On its
            own connection: the readings use the Reader's at the same time, and a connection runs one query at once."""
            own = await asyncpg.connect(owner_dsn())
            try:
                await follow_on(own)
            finally:
                await own.close()

        async def follow_on(conn: asyncpg.Connection) -> None:
            while time.time() < start + give_up:
                rows = await conn.fetch(
                    "SELECT id, recipient, status, attempts, updated_at, left(last_response, 100) AS response FROM email_log "
                    "WHERE id > $1 AND template = 'invite' ORDER BY id", reader.base["email_log"])
                for row in rows:
                    key = (row["status"], row["attempts"])
                    if seen.get(row["id"]) != key:
                        seen[row["id"]] = key
                        history.setdefault(row["recipient"], []).append(
                            {"t": round(row["updated_at"].timestamp() - start, 1), "status": row["status"],
                             "attempts": row["attempts"], "response": row["response"]})
                if (len(rows) == 20 and all(r["status"] == "sent" for r in rows) and time.time() > start + retry_at):
                    return
                await asyncio.sleep(1)

        async def readings_until_done(follower: asyncio.Task) -> None:
            while not follower.done():
                began = time.time()
                readings.append(await reader.reading(start))
                await asyncio.sleep(max(0.0, 1.0 - (time.time() - began)))

        follower = asyncio.create_task(follow())
        await together(
            readings_until_done(follower), follower,
            at(start, 0, "Mailpit stopped", in_thread(lab.stop, "mailpit"), marks),
            at(start, 2, "Batch A: 10 invites", lambda: batch("A"), marks),
            at(start, b_at, "Batch B: 10 invites", lambda: batch("B"), marks),
            at(start, up_at, "Mailpit started again", in_thread(lab.start, "mailpit"), marks),
            at(start, retry_at, "Retry pressed (POST /admin/emails/retry-failed)", retry, marks))
        await asyncio.sleep(3)
        readings.append(await reader.reading(start))
        mail = await mailpit_messages()
        to = Counter(address for m in mail for address in m["to"])
        result = {
            "drill": "mail", "how": "Stop the lab's Mailpit (SIGTERM) for 12 minutes. An admin invites 10 people at once "
            "(batch A), and 10 more 6 minutes in (batch B). Mailpit comes back at 12 minutes; half a minute later the "
            "admin presses Retry on the Email log page.",
            "expected": "Emails retry at +10 s, +1 m, +10 m; the rest land in email.dlq; Retry delivers each exactly once.",
            "started_at": start, "marks": sorted(marks, key=lambda m: m["t"]), "invites": invites, "retry": retried,
            "history": history, "readings": readings, "mailpit": dict(to),
            "logs": {"api": log_counts(stack.api_log, start), "worker": log_counts(stack.worker_log, start)}}
        checks = result["checks"] = []
        a = {e: h for e, h in history.items() if e.startswith("drill-a")}
        b = {e: h for e, h in history.items() if e.startswith("drill-b")}

        def tries(h: list) -> list[float]:
            """When each attempt ended (attempts 1, 2, 3, 4 …), for one email."""
            return [step["t"] for step in h if step["status"] in ("retrying", "failed", "sent")]

        gaps = [[round(y - x) for x, y in zip(tries(h), tries(h)[1:4])] for h in a.values()]
        on_time = all(len(g) == 3 and abs(g[0] - 10) <= 3 and abs(g[1] - 60) <= 3 and abs(g[2] - 600) <= 5 for g in gaps)
        check(checks, "Each email was tried again at +10 s, +1 m and +10 m",
              len(a) == 10 and on_time, f"batch A's gaps between tries: {sorted(set(map(tuple, gaps)))} seconds")
        before_up = [r for r in readings if r["t"] < up_at - 1]
        dlq = (before_up[-1]["queues"] or {}).get("email.send.dlq", 0) if before_up else None
        failed_a = sum(1 for h in a.values() if any(s["status"] == "failed" and s["attempts"] == 4 for s in h))
        check(checks, "After its fourth try failed, batch A waited in email.send.dlq", dlq == 10 and failed_a == 10,
              f"{failed_a} of batch A failed for good after 4 tries; email.send.dlq held {dlq} just before Mailpit came back")
        a_sent = sum(1 for h in a.values() if h[-1]["status"] == "sent")
        check(checks, "Retry delivered each of batch A exactly once",
              retried.get("retried") == 10 and a_sent == 10 and all(to[e] == 1 for e in a),
              f"Retry answered {retried.get('status')} ({retried.get('retried')} retried, {retried.get('missing')} missing); "
              f"{a_sent} of batch A sent; emails in Mailpit per person: {sorted(set(to[e] for e in a))}")
        b_tries = [tries(h) for h in b.values()]
        b_sent_at = [h[-1]["t"] for h in b.values() if h[-1]["status"] == "sent"]
        b_ok = (len(b) == 10 and len(b_sent_at) == 10 and all(len(t) == 4 for t in b_tries)
                and not any(s["status"] == "failed" for h in b.values() for s in h) and all(to[e] == 1 for e in b))
        check(checks, "Batch B, sent 6 minutes in, got through on its +10 m try", b_ok,
              f"{len(b_sent_at)} of batch B sent, each on try {sorted(set(len(t) for t in b_tries))}, at "
              f"{min(b_sent_at, default=0) / 60:.1f}–{max(b_sent_at, default=0) / 60:.1f} min; none failed for good")
        last = readings[-1]
        left = {name: n for name, n in (last["queues"] or {}).items() if name.startswith("email.")}
        check(checks, "Nothing was sent twice and nothing was left waiting", len(mail) == 20 and not left,
              f"{len(mail)} emails in Mailpit for 20 invites; email queues still holding messages: {left or 'none'}")
        save(result)


def per_second_log(path: Path, start: float, until_: float) -> list[dict]:
    """Failed Kafka sends and lost clicks in each second of a run, from the API's log (for the report's chart)."""
    seconds: dict[int, Counter] = {}
    for line in path.read_text(errors="replace").splitlines():
        found = LOG_LINE.match(line)
        if not found:
            continue
        second = int(time.mktime(time.strptime(found[1], "%Y-%m-%d %H:%M:%S")) - start)
        if not -1 <= second <= until_ - start:
            continue
        if found[4].startswith("Kafka didn't take a click"):
            seconds.setdefault(second, Counter())["kafka_sends_failed"] += 1
        elif found[4].startswith("Click buffer full"):
            seconds.setdefault(second, Counter())["clicks_lost"] += 1
    return [{"second": s, **c} for s, c in sorted(seconds.items())]


def count_log(label: str, api_log: str, worker_log: str | None = None) -> None:
    """Adds what the API's (and worker's) log says about a load run to its result file."""
    path = OUT / f"{label}.json"
    result = json.loads(path.read_text())
    until_ = result["ended_at"] + 60
    result["logs"] = {"api": log_counts(Path(api_log), result["started_at"], until_),
                      "api_per_second": per_second_log(Path(api_log), result["started_at"], until_)}
    if worker_log:
        result["logs"]["worker"] = log_counts(Path(worker_log), result["started_at"], until_)
    path.write_text(json.dumps(result, indent=1))
    print(f"{label}: {result['logs']['api']}, {len(result['logs']['api_per_second'])} seconds with a failed send or a lost click")


# ---------- a drill needs an awake computer ----------


class Slept(RuntimeError):
    """The computer slept during a drill."""


async def stop_if_asleep() -> None:
    """Raises Slept once the computer has slept. The wall clock (time.time) keeps counting while it sleeps and the
    monotonic clock doesn't (on macOS and on Linux), so the gap between the two grows by the time spent asleep."""
    gap = time.time() - time.monotonic()
    while True:
        await asyncio.sleep(1)
        slept = time.time() - time.monotonic() - gap
        if slept > 5:  # more than a clock correction could explain
            raise Slept(f"the computer slept for about {slept:.0f} s during the drill, so its timings mean nothing. "
                        "Keep it awake (lid open, ideally on power) and run the drill again.")


async def awake(drill) -> None:
    """Runs a drill; if the computer sleeps meanwhile, stops it. Its `finally` (drill_stack) still stops its API and
    worker, closes a cut switch and starts a stopped Kafka or Mailpit, so the lab is left as it was."""
    work, watcher = asyncio.create_task(drill), asyncio.create_task(stop_if_asleep())
    await asyncio.wait({work, watcher}, return_when=asyncio.FIRST_COMPLETED)
    if not work.done():  # the watcher only ends by raising Slept
        work.cancel()
        await asyncio.wait({work})
        watcher.result()
    watcher.cancel()
    work.result()  # the drill's own error, if it had one


DRILLS = {"postgres": drill_postgres, "rabbitmq": drill_rabbitmq, "kafka": drill_kafka, "overflow": drill_overflow,
          "kill": drill_kill, "otp": drill_otp, "mail": drill_mail}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("drill", choices=[*DRILLS, "count-log"])
    parser.add_argument("more", nargs="*", help="count-log: <label> <api.log> [worker.log]")
    args = parser.parse_args()
    if args.drill == "count-log":
        count_log(*args.more)
    else:
        try:
            asyncio.run(awake(DRILLS[args.drill]()))
        except Slept as slept:
            sys.exit(f"{args.drill}: stopped, {slept}")
