"""Counts, for each run, the rate-limit checks that couldn't be done in time, from the API's log, and adds the
number to the run's result file as "limit_checks_failed".

    .venv/bin/python loadtest/limiter_log.py postgres path/to/api.log [label …]

With labels, only those runs are updated (for a run made with its own API and log).

Why: a redirect's rate-limit check gets RATE_LIMIT_TIMEOUT_MS (100 ms). When the counter's backend doesn't
answer in time, the redirect limiter fails OPEN (the visitor is let through, so a slow Postgres doesn't take
links down). Under heavy load those requests weren't limited at all, which the latency numbers alone don't show.
The API logs them in one of two ways:
    before the fix   one warning per request:   "Rate limit ip, code couldn't be checked (postgres): TimeoutError()"
    after the fix    one line a second at most: "… couldn't be checked … in the last second 812 let through unchecked …"
Both are read (the totals also show on /health as limit_checks_skipped, per API process).

The log only has whole seconds, so a run's window is its start and end time widened by a second each way.
Runs made before load.py recorded times: the window ends at the result file's time (it is written right after the run).
Only counts per second are kept (limiter_timeouts.json); the log itself is not copied.
"""

import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
MARK = "couldn't be checked"
SUMMARY = re.compile(r"in the last second (\d+) let through unchecked")


def per_second(log: Path) -> Counter:
    counts = Counter()
    with log.open(errors="replace") as file:
        for line in file:
            if MARK in line:
                second = int(time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")))
                summary = SUMMARY.search(line)
                # A summary covers the second before it was written; an old-style line is one request.
                counts[second] += int(summary.group(1)) if summary else 1
    return counts


def main() -> None:
    mode, log, labels = sys.argv[1], Path(sys.argv[2]), set(sys.argv[3:])
    folder = HERE / "results" / mode
    counts = per_second(log)
    if not labels:  # the whole series' log
        (folder / "limiter_timeouts.json").write_text(json.dumps({str(k): v for k, v in sorted(counts.items())}))
    for path in sorted(folder.glob("*.json")):
        if path.name == "limiter_timeouts.json" or (labels and path.stem not in labels):
            continue
        result = json.loads(path.read_text())
        if "started_at" in result:
            start, end = result["started_at"], result["ended_at"]
        else:  # older run: ends when its file was written (after a few seconds of after-checks)
            end = path.stat().st_mtime
            start = end - result["seconds"] - 5
        failed = sum(n for second, n in counts.items() if start - 1 <= second <= end + 1)
        result["limit_checks_failed"] = failed
        path.write_text(json.dumps(result, indent=1))
        print(f"{path.stem:24} {failed:>8,} of {result['requests']:>8,} requests ({failed / max(result['requests'], 1):.0%}) not rate-limited")


if __name__ == "__main__":
    main()
