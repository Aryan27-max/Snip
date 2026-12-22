"""The load script for the scaling lab (PRD v1.1 section 12, AC13). Sends GET /<code> as fast as it can from
N virtual users, and measures what the server and Postgres do meanwhile.

    python loadtest/load.py --users 100 --seconds 60 --links many --ips many --label run1
    python loadtest/load.py --burst --label run5           # the :59 → :00 burst against one IP

Each virtual user is a loop: send a request, wait for the answer, send the next (no pause). So --users is how
many requests are in flight at once. They are spread over --processes Python processes, so the load script
itself isn't what runs out of CPU.

--links many   every request picks one of the seeded codes (load-0001 … load-1000) at random
--links one    every request opens the same code (one hot link)
--ips many     every request comes "from" a different random IP, sent as X-Forwarded-For, so no single IP
               reaches the 300-a-minute limit (like many visitors). The API trusts that header only because
               the load test's own address (127.0.0.1) is in TRUSTED_PROXIES, as the README explains.
--ips one      every request from the same IP: one counter row in rate_limits takes every update

While the load runs, monitor.py samples Postgres every half second (connections, wait events, dead tuples,
WAL, CPU). The result, with the latency percentiles, goes to loadtest/results/<mode>/<label>.json.
Run it only against a THROWAWAY copy: it adds rows to clicks and rate_limits.
"""

import argparse
import asyncio
import json
import multiprocessing
import os
import random
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).parent
CODES = [f"load-{n:04d}" for n in range(1, 1001)]  # seeded by seed.py


def random_ip() -> str:
    return f"{random.randint(1, 223)}.{random.randint(0, 255)}.{random.randint(0, 255)}.{random.randint(1, 254)}"


PHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Version/18.1 Mobile/15E148 Safari/604.1")


async def fetch(reader, writer, host: str, code: str, ip: str) -> int:
    """One GET /<code> on an open keep-alive connection; returns the status code. A tiny HTTP/1.1 client:
    a general one (httpx) spends about 2 ms of CPU per request, and then the load script, not the server,
    would set the pace. The API's answers always carry Content-Length, so the body is easy to skip."""
    writer.write(
        f"GET /{code} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: {PHONE}\r\n"
        f"Referer: https://l.instagram.com/\r\nX-Forwarded-For: {ip}\r\n\r\n".encode()  # tapped in an Instagram bio
    )
    head = await reader.readuntil(b"\r\n\r\n")
    status = int(head[9:12])
    length = 0
    for line in head.split(b"\r\n"):
        if line[:15].lower() == b"content-length:":
            length = int(line[15:])
    if length:
        await reader.readexactly(length)
    return status


async def users(base: str, count: int, until: float, links: str, ips: str, one_ip: str, out: list) -> None:
    """`count` virtual users in this process, until the clock reaches `until`. Each has its own keep-alive
    connection, like a phone's browser. Each answer is saved as (seconds since 1970 when it was sent,
    milliseconds it took, status code or 0 for a failure)."""
    parts = urlsplit(base)
    host, port = parts.hostname, parts.port or 80

    async def user():
        reader = writer = None
        while (sent := time.time()) < until:
            code = random.choice(CODES) if links == "many" else CODES[0]
            ip = random_ip() if ips == "many" else one_ip
            started = time.perf_counter()
            try:
                if writer is None:
                    reader, writer = await asyncio.open_connection(host, port)
                status = await asyncio.wait_for(fetch(reader, writer, f"{host}:{port}", code, ip), 30)
            except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError):
                status = 0  # couldn't connect, timed out, connection dropped: open a new one next time
                if writer is not None:
                    writer.close()
                reader = writer = None
            out.append((sent, (time.perf_counter() - started) * 1000, status))
        if writer is not None:
            writer.close()

    await asyncio.gather(*(user() for _ in range(count)))


def process_main(base, count, start, until, links, ips, one_ip, queue) -> None:
    try:
        import uvloop  # comes with uvicorn[standard]: a faster event loop, so the client keeps up

        uvloop.install()
    except ImportError:
        pass
    out: list = []
    time.sleep(max(0.0, start - time.time()))  # every process starts at the same moment
    asyncio.run(users(base, count, until, links, ips, one_ip, out))
    queue.put(out)


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(len(values) * p / 100))], 2)


def summarise(answers: list, start: float, seconds: float) -> dict:
    took = [ms for _, ms, status in answers if status]
    statuses = Counter(status for _, _, status in answers)
    per_second = {}
    for sent, ms, status in answers:
        second = int(sent - start)
        bucket = per_second.setdefault(second, {"requests": 0, "ms": [], "statuses": Counter()})
        bucket["requests"] += 1
        bucket["statuses"][status] += 1
        if status:
            bucket["ms"].append(ms)
    timeline = [
        {"second": s, "requests": b["requests"], "p50": percentile(b["ms"], 50), "p95": percentile(b["ms"], 95),
         "statuses": dict(b["statuses"])}
        for s, b in sorted(per_second.items()) if 0 <= s < seconds
    ]
    return {
        "requests": len(answers), "rps": round(len(answers) / seconds, 1),
        "statuses": {str(k): v for k, v in sorted(statuses.items())},
        "p50_ms": percentile(took, 50), "p95_ms": percentile(took, 95), "p99_ms": percentile(took, 99),
        "max_ms": round(max(took), 1) if took else None, "timeline": timeline,
    }


def run(base: str, users_total: int, seconds: float, links: str, ips: str, processes: int, start: float) -> list:
    one_ip = random_ip()  # a fresh address: no counter yet this minute
    processes = max(1, min(processes, users_total))
    split = [users_total // processes + (1 if i < users_total % processes else 0) for i in range(processes)]
    queue = multiprocessing.get_context("spawn").Queue()
    workers = [
        multiprocessing.get_context("spawn").Process(
            target=process_main, args=(base, n, start, start + seconds, links, ips, one_ip, queue))
        for n in split
    ]
    for w in workers:
        w.start()
    answers = []
    for _ in workers:
        answers += queue.get()
    for w in workers:
        w.join()
    return answers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="http://127.0.0.1:8001")
    parser.add_argument("--users", type=int, default=10)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--links", choices=["many", "one"], default="many")
    parser.add_argument("--ips", choices=["many", "one"], default="many")
    parser.add_argument("--processes", type=int, default=4)
    parser.add_argument("--burst", action="store_true", help="the :59 → :00 burst from one IP (run 5)")
    parser.add_argument("--label", required=True)
    parser.add_argument("--mode", default=os.getenv("LOAD_MODE", "postgres"), help="results folder: postgres, redis or module4")
    args = parser.parse_args()

    from monitor import Monitor  # loadtest/monitor.py

    if args.burst:
        # 50 users from one IP, from second :58 of a minute to second :02 of the next. The limiter counts per
        # fixed minute, so it allows 300 before :00 and 300 more after it: 600 in a few seconds, 2× the limit.
        args.users, args.links, args.ips = 50, "many", "one"
        now = time.time()
        start = (now // 60 + 1) * 60 - 2  # :58 of the next minute
        if start - now < 5:
            start += 60  # too close: the one after
        args.seconds = 4.0
    else:
        start = time.time() + 3  # time for the processes to start

    monitor = Monitor(base=args.base)
    asyncio.run(monitor.before())
    print(f"{args.label}: {args.users} users, {args.seconds:g} s, links={args.links}, ips={args.ips}, starts in {start - time.time():.0f} s", flush=True)
    sampler = multiprocessing.get_context("spawn").Process(target=Monitor.sample_until, args=(start, start + args.seconds, HERE / ".samples.json"))
    sampler.start()
    answers = run(args.base, args.users, args.seconds, args.links, args.ips, args.processes, start)
    sampler.join()
    result = {
        "label": args.label, "mode": args.mode, "users": args.users, "seconds": args.seconds,
        "links": args.links, "ips": args.ips, **summarise(answers, start, args.seconds),
        "started_at": start, "ended_at": start + args.seconds,  # Unix times: to match the API log (limiter_log.py)
    }
    if args.burst:
        minute = start + 2
        ok_before = sum(1 for sent, _, s in answers if s == 302 and sent < minute)
        ok_after = sum(1 for sent, _, s in answers if s == 302 and sent >= minute)
        result["burst"] = {"limit": 300, "allowed_before_00": ok_before, "allowed_after_00": ok_after,
                           "allowed_in_4_seconds": ok_before + ok_after}
    result["postgres"] = asyncio.run(monitor.after(HERE / ".samples.json", result["statuses"].get("302", 0), args.seconds))
    result["queue"] = result["postgres"].pop("queue")  # the click queue's depth over time (redis mode)
    out = HERE / "results" / args.mode / f"{args.label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1))
    pg = result["postgres"]
    print(f"  {result['requests']:,} requests · {result['rps']:,} req/s · p50 {result['p50_ms']} ms · p95 {result['p95_ms']} ms · "
          f"p99 {result['p99_ms']} ms · statuses {result['statuses']}", flush=True)
    print(f"  Postgres: max {pg['connections_max']} connections ({pg['active_max']} active) · lock waits seen {pg['lock_wait_samples']} · "
          f"dead tuples rate_limits {pg['tables']['rate_limits']['n_dead_tup']:,} clicks {pg['tables']['clicks']['n_dead_tup']:,} · "
          f"WAL {pg['wal_mb']} MB · clicks saved {pg['clicks_saved']:,} of {pg['clicks_expected']:,}", flush=True)
    if q := result["queue"]:
        print(f"  Click queue: at most {q['max_waiting']:,} waiting (at {q['max_waiting_at_s']:g} s) · {q['waiting_at_end_of_load']:,} "
              f"when the load stopped · empty {q['drained_after_load_s']} s after it · in {q['in_per_s_avg']:,}/s, "
              f"saved {q['saved_per_s_avg']:,}/s on average", flush=True)


if __name__ == "__main__":
    main()
