"""What Postgres does during a load run: the numbers the PRD's scaling lab asks for (section 12).

    before()        resets the throwaway copy so every run starts the same: empties rate_limits and clicks
                    (and, in redis mode, Redis DB 14), CHECKPOINT, then notes the counters
    sample_until()  every half second during the run (in its own process):
                      pg_stat_activity   connections, how many are working, and what they wait for:
                                         Lock:tuple / Lock:transactionid = row-lock queues, LWLock:WALWrite and
                                         IO:WALSync = waiting for the disk to save a commit
                      ps                 CPU used by Postgres, the API, the worker, Redis and the load script
    after()         waits for queued clicks to be saved (redis mode), then the differences:
                      pg_stat_user_tables   rows inserted / updated, dead tuples, autovacuum runs, table size
                      pg_current_wal_lsn    WAL written (MB)
                      count(*) FROM clicks  saved clicks, against the number of 302s (AC9)

It connects as the database OWNER (MIGRATIONS_DATABASE_URL from loadtest/env.py), because only the owner
sees every connection and can TRUNCATE. loadtest/env.py makes sure that's the throwaway copy.
"""

import asyncio
import json
import os
import subprocess
import time
from collections import Counter

import asyncpg
import httpx

TABLES = ("rate_limits", "clicks")
DRAIN_SECONDS = 180  # redis mode: after the load, keep watching the click queue until it's empty, at most this long


def _dsn() -> str:
    url = os.environ["MIGRATIONS_DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    assert "/snip_load" in url, "the monitor only runs against the throwaway snip_load database"
    return url


async def _snapshot(conn) -> dict:
    tables = {}
    for row in await conn.fetch(
        "SELECT relname, n_live_tup, n_dead_tup, n_tup_ins, n_tup_upd, n_tup_hot_upd, n_tup_del, autovacuum_count, "
        "pg_total_relation_size(relid) AS bytes FROM pg_stat_user_tables WHERE relname = ANY($1)", list(TABLES)):
        tables[row["relname"]] = dict(row)
    return {
        "tables": tables,
        "wal": int(await conn.fetchval("SELECT pg_current_wal_lsn() - '0/0'::pg_lsn")),
        "commits": await conn.fetchval("SELECT xact_commit FROM pg_stat_database WHERE datname = current_database()"),
        "clicks": await conn.fetchval("SELECT count(*) FROM clicks"),
    }


def _kind(command: str) -> str | None:
    if "postgres" in command and "psql" not in command:
        return "postgres"
    if "uvicorn main:app" in command:
        return "api"
    if "-m worker" in command:
        return "worker"
    if "kafka.Kafka" in command and "snip-lab" in command:  # the Module 4 lab's own broker (lab.py), not yours
        return "kafka"
    if "redis-server" in command:
        return "redis"
    if "loadtest/load.py" in command:
        return "load"
    return None


def _cpu() -> dict:
    """CPU now, in % of one core, by program (ps; macOS averages it over the last few seconds). A process
    counts for the program it was started by: uvicorn's worker processes are the API, load.py's are the load."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,pcpu=,command="], capture_output=True, text=True).stdout
    procs = {}
    for line in out.splitlines():
        pid, ppid, cpu, command = (line.split(None, 3) + [""])[:4]
        procs[int(pid)] = (int(ppid), float(cpu or 0), command)
    use = Counter()
    for pid, (ppid, cpu, command) in procs.items():
        kind, parent = _kind(command), ppid
        while kind is None and parent in procs and parent > 1:  # a child process: whose is it?
            kind, parent = _kind(procs[parent][2]), procs[parent][0]
        if kind:
            use[kind] += cpu
    return dict(use)


async def _queue(start: float, end: float) -> list:
    """Redis mode (Module 4): the click queue about once a second, read from Kafka itself (not /health, which a
    busy API answers late): clicks published ("end"), saved ("done": the worker commits a batch only once Postgres
    has it) and waiting ("behind", the PRD's clicks.write depth). After the load it goes on until the queue is
    empty, at most DRAIN_SECONDS, to see it drain. A reading Kafka couldn't answer is kept as None."""
    from services.messaging import kafka  # the app's own helper (the System health page uses it too)

    group, topic = kafka.click_writer_group(), kafka.CLICKS.full_name
    out: list = []
    await asyncio.sleep(max(0.0, start - time.time()))
    while (now := time.time()) < end + DRAIN_SECONDS:
        found = await kafka.progress(group, topic)
        out.append({"t": round(now - start, 2), **({k: found[k] for k in ("end", "done", "behind")} if found
                                                    else {"end": None, "done": None, "behind": None})})
        if now > end + 2 and found and found["behind"] == 0:
            break  # drained
        await asyncio.sleep(max(0.0, 1.0 - (time.time() - now)))
    return out


def _queue_summary(queue: list, seconds: float | None) -> dict | None:
    """The click queue in a few numbers, plus a per-second line for the report's chart."""
    known = [q for q in queue if q["behind"] is not None]
    if not known:
        return None
    seconds = seconds if seconds is not None else known[-1]["t"]
    line = []
    for a, b in zip(known, known[1:]):
        gap = b["t"] - a["t"]
        line.append({"t": b["t"], "waiting": b["behind"], "in_per_s": round((b["end"] - a["end"]) / gap),
                     "saved_per_s": round((b["done"] - a["done"]) / gap)})
    peak = max(known, key=lambda q: q["behind"])
    during = [p for p in line if p["t"] <= seconds]
    at_end = min(known, key=lambda q: abs(q["t"] - seconds))
    drained = next((q["t"] for q in known if q["t"] > seconds and q["behind"] == 0), None)
    return {
        "max_waiting": peak["behind"], "max_waiting_at_s": peak["t"], "waiting_at_end_of_load": at_end["behind"],
        "drained_at_s": drained, "drained_after_load_s": None if drained is None else round(drained - seconds, 1),
        "in_per_s_avg": round(sum(p["in_per_s"] for p in during) / max(1, len(during))),
        "saved_per_s_avg": round(sum(p["saved_per_s"] for p in during) / max(1, len(during))),
        "saved_per_s_max": max((p["saved_per_s"] for p in line), default=0),
        "readings": len(known), "readings_failed": len(queue) - len(known), "timeline": line,
    }


class Monitor:
    def __init__(self, base: str):
        self.base = base
        self.start: dict = {}
        self.lost_before = 0

    async def _health(self) -> dict:
        async with httpx.AsyncClient(timeout=5) as client:
            return (await client.get(f"{self.base}/health")).json()

    async def before(self) -> None:
        conn = await asyncpg.connect(_dsn())
        try:
            await conn.execute("TRUNCATE rate_limits, clicks")
            await conn.execute("CHECKPOINT")  # the first change to each page after a checkpoint writes the whole page to WAL
            if os.getenv("REDIS_URL", "").endswith("/14"):  # loadtest/env.py: the throwaway Redis DB
                from redis.asyncio import Redis

                r = Redis.from_url(os.environ["REDIS_URL"])
                await r.flushdb()  # limiter counters, link cache
                await r.aclose()
            await asyncio.sleep(1.5)  # table statistics reach pg_stat_user_tables about once a second
            self.start = await _snapshot(conn)
        finally:
            await conn.close()
        self.lost_before = (await self._health()).get("clicks_lost", 0)

    @staticmethod
    def sample_until(start: float, end: float, path) -> None:
        async def run():
            conn = await asyncpg.connect(_dsn())
            samples = []
            queue = asyncio.create_task(_queue(start, end)) if os.getenv("REDIRECT_MODE") == "redis" else None
            try:
                await asyncio.sleep(max(0.0, start - time.time()))
                while (now := time.time()) < end + 0.5:
                    rows = await conn.fetch(
                        "SELECT state, wait_event_type, wait_event, count(*) AS n FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid() AND backend_type = 'client backend' "
                        "GROUP BY 1, 2, 3")
                    waits = {f"{r['wait_event_type']}:{r['wait_event']}": r["n"] for r in rows
                             if r["state"] == "active" and r["wait_event_type"]}
                    sample = {
                        "t": round(now - start, 2), "connections": sum(r["n"] for r in rows),
                        "active": sum(r["n"] for r in rows if r["state"] == "active"), "waits": waits, "cpu": _cpu(),
                    }
                    if len(samples) % 4 == 0:  # every 2 seconds: dead tuples and autovacuum, to see them build up
                        try:
                            sample["tables"] = {r["relname"]: {"dead": r["n_dead_tup"], "live": r["n_live_tup"], "autovacuums": r["autovacuum_count"]}
                                                for r in await conn.fetch(
                                                    "SELECT relname, n_dead_tup, n_live_tup, autovacuum_count FROM pg_stat_user_tables "
                                                    "WHERE relname = ANY($1)", list(TABLES))}
                        except Exception:
                            pass
                    samples.append(sample)
                    await asyncio.sleep(max(0.0, 0.5 - (time.time() - now)))
            finally:
                await conn.close()
            path.write_text(json.dumps({"postgres": samples, "queue": await queue if queue else []}))

        asyncio.run(run())

    async def after(self, samples_path, ok_redirects: int, seconds: float | None = None) -> dict:
        # redis mode: clicks are saved by the worker from the queue. Wait until it has caught up (at most 2 minutes).
        waited = time.time()
        while time.time() - waited < 120 and (await self._health()).get("click_queue", 0) > 0:
            await asyncio.sleep(0.5)
        drained_in = round(time.time() - waited, 1)
        await asyncio.sleep(1.5)
        conn = await asyncpg.connect(_dsn())
        try:
            end = await _snapshot(conn)
        finally:
            await conn.close()
        saved = json.loads(samples_path.read_text())
        samples_path.unlink()
        samples, queue = (saved, []) if isinstance(saved, list) else (saved["postgres"], saved["queue"])

        waits = Counter()
        for s in samples:
            waits.update(s["waits"])
        lock_waiters = [sum(n for event, n in s["waits"].items() if event.startswith("Lock:")) for s in samples]
        cpu = Counter()
        for s in samples[1:]:  # the first sample still shows the idle seconds before the run
            cpu.update(s["cpu"])
        cpu_samples = max(1, len(samples) - 1)

        tables = {}
        for name in TABLES:
            a, b = self.start["tables"].get(name, {}), end["tables"].get(name, {})
            tables[name] = {
                "inserted": b.get("n_tup_ins", 0) - a.get("n_tup_ins", 0),
                "updated": b.get("n_tup_upd", 0) - a.get("n_tup_upd", 0),
                "hot_updated": b.get("n_tup_hot_upd", 0) - a.get("n_tup_hot_upd", 0),
                "n_live_tup": b.get("n_live_tup", 0), "n_dead_tup": b.get("n_dead_tup", 0),
                "autovacuum_runs": b.get("autovacuum_count", 0) - a.get("autovacuum_count", 0),
                "size_mb": round(b.get("bytes", 0) / 1e6, 2),
            }
        lost = (await self._health()).get("clicks_lost", 0) - self.lost_before
        return {
            "samples": len(samples),
            "connections_max": max((s["connections"] for s in samples), default=0),
            "active_max": max((s["active"] for s in samples), default=0),
            "active_avg": round(sum(s["active"] for s in samples) / max(1, len(samples)), 1),
            "lock_wait_samples": sum(lock_waiters), "lock_waiters_max": max(lock_waiters, default=0),
            "waits": dict(waits.most_common(12)),
            "cpu_avg_percent": {k: round(v / cpu_samples) for k, v in cpu.items()},
            "tables": tables,
            "wal_mb": round((end["wal"] - self.start["wal"]) / 1e6, 1),
            "commits": end["commits"] - self.start["commits"],
            "clicks_saved": end["clicks"] - self.start["clicks"], "clicks_expected": ok_redirects,
            "clicks_lost_counter": lost, "queue_drained_in_s": drained_in,
            "queue": _queue_summary(queue, seconds),  # redis mode: the click queue's depth (None in postgres mode)
            "timeline": [{"t": s["t"], "connections": s["connections"], "active": s["active"],
                          "lock_waiters": w} for s, w in zip(samples, lock_waiters)],
            "tables_timeline": [{"t": s["t"], **s["tables"]} for s in samples if "tables" in s],
        }
