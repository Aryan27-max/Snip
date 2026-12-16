"""Builds loadtest/report.html from loadtest/results/*/*.json: the load-test report the PRD asks for (AC13):
p50/p95, requests per second, DB connections in use, row-lock waits and dead tuples at 4 load levels, the
point where it broke, and the answers to Q1–Q5.

    .venv/bin/python loadtest/report.py

One self-contained page: the charts are drawn here as SVG, so it opens offline and prints. The written
findings are in findings.html next to this file (written after looking at the numbers).
"""

import html
import json
from pathlib import Path

HERE = Path(__file__).parent
MODES = {"postgres": ("Postgres only (Module 2)", "#4338ca"), "redis": ("Redis limiter + cache + queue (Modules 3–4)", "#b45309")}
SHORT = {"postgres": "Postgres only", "redis": "Redis"}  # line labels on the charts
LEVELS = [("run1-10-users", 10), ("level-100-users", 100), ("run3-500-users", 500), ("run4-1000-users", 1000)]
INK, MUTED, GRID = "#111827", "#6b7280", "#e5e7eb"


def load() -> dict:
    results = {}
    for mode in MODES:
        for path in sorted((HERE / "results" / mode).glob("*.json")):
            if path.name == "limiter_timeouts.json":  # counts per second, not a run
                continue
            results.setdefault(mode, {})[path.stem] = json.loads(path.read_text())
    return results


def esc(value) -> str:
    return html.escape(str(value))


def num(value, digits=0) -> str:
    if value is None:
        return "—"
    return f"{value:,.{digits}f}"


def nice_max(value: float) -> float:
    """A round number at or above value, for the top of an axis."""
    if value <= 0:
        return 1
    step = 10 ** (len(str(int(value))) - 1)
    for m in (1, 2, 2.5, 5, 10):
        if m * step >= value:
            return m * step
    return 10 * step


def line_chart(title: str, series: list[tuple[str, str, list[tuple[float, float]]]], x_label: str, y_label: str,
               x_ticks: list[float] | None = None, log_x: bool = False, width=640, height=260) -> str:
    """One y axis (never two), a recessive grid, 2px lines, 8px markers, each line named at its end."""
    import math

    left, right, top, bottom = 56, 150, 16, 40
    xs = [x for _, _, pts in series for x, _ in pts]
    ys = [y for _, _, pts in series for _, y in pts if y is not None]
    if not xs or not ys:
        return ""
    fx = (lambda v: math.log10(v)) if log_x else (lambda v: v)
    x0, x1 = fx(min(xs)), fx(max(xs))
    y1 = nice_max(max(ys))
    px = lambda v: left + (fx(v) - x0) / ((x1 - x0) or 1) * (width - left - right)
    py = lambda v: top + (1 - v / y1) * (height - top - bottom)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(title)}" class="chart">']
    for i in range(5):
        v = y1 * i / 4
        parts.append(f'<line x1="{left}" x2="{width - right}" y1="{py(v):.1f}" y2="{py(v):.1f}" stroke="{GRID}"/>')
        parts.append(f'<text x="{left - 8}" y="{py(v) + 4:.1f}" text-anchor="end" class="tick">{num(v)}</text>')
    for x in (x_ticks or sorted(set(xs))):
        parts.append(f'<text x="{px(x):.1f}" y="{height - bottom + 18}" text-anchor="middle" class="tick">{num(x)}</text>')
    parts.append(f'<text x="{left + (width - left - right) / 2}" y="{height - 4}" text-anchor="middle" class="axis">{esc(x_label)}</text>')
    parts.append(f'<text x="12" y="{top + (height - top - bottom) / 2}" text-anchor="middle" class="axis" transform="rotate(-90 12 {top + (height - top - bottom) / 2})">{esc(y_label)}</text>')
    for name, colour, pts in series:
        pts = [(x, y) for x, y in pts if y is not None]
        if not pts:
            continue
        path = " ".join(f"{'M' if i == 0 else 'L'}{px(x):.1f},{py(y):.1f}" for i, (x, y) in enumerate(pts))
        parts.append(f'<path d="{path}" fill="none" stroke="{colour}" stroke-width="2"/>')
        if len(pts) <= 12:
            for x, y in pts:
                parts.append(f'<circle cx="{px(x):.1f}" cy="{py(y):.1f}" r="4" fill="{colour}" stroke="#fff" stroke-width="2">'
                             f'<title>{esc(name)}: {num(y, 1)} at {num(x)}</title></circle>')
        lx, ly = pts[-1]
        parts.append(f'<text x="{px(lx) + 8:.1f}" y="{py(ly) + 4:.1f}" class="label">{esc(name)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def table(headers: list[str], rows: list[list[str]], numeric_from: int = 1) -> str:
    head = "".join(f'<th class="{"num" if i >= numeric_from else ""}">{esc(h)}</th>' for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(f'<td class="{"num" if i >= numeric_from else ""}">{c}</td>' for i, c in enumerate(r)) + "</tr>" for r in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def statuses(run: dict) -> str:
    s = run["statuses"]
    return " · ".join(f"{k}: {num(v)}" for k, v in s.items()) if s else "—"


def skipped(run: dict) -> str:
    """Requests whose rate-limit check timed out and were let through (fail open), from the API log."""
    n = run.get("limit_checks_failed")
    if n is None:
        return "not measured"
    return f"{num(n)} ({n / max(run['requests'], 1):.0%})"


def level_rows(runs: dict) -> list[list[str]]:
    rows = []
    for label, users in LEVELS:
        r = runs.get(label)
        if not r:
            continue
        pg = r["postgres"]
        errors = r["statuses"].get("0", 0) + sum(v for k, v in r["statuses"].items() if k.startswith("5"))
        rows.append([
            f"{users:,} users · {num(r['seconds'])} s", num(r["rps"]), num(r["p50_ms"], 1), num(r["p95_ms"], 1), num(r["p99_ms"], 1),
            num(errors), skipped(r), f"{num(pg['active_avg'], 1)} / {pg['active_max']}", num(pg["lock_wait_samples"]),
            num(pg["tables"]["rate_limits"]["n_dead_tup"]), num(pg["tables"]["clicks"]["n_dead_tup"]),
            num(pg["tables"]["rate_limits"]["autovacuum_runs"] + pg["tables"]["clicks"]["autovacuum_runs"]),
            num(pg["wal_mb"], 1), f"{num(pg['cpu_avg_percent'].get('api', 0))}% / {num(pg['cpu_avg_percent'].get('postgres', 0))}%",
            f"{num(pg['clicks_saved'])} / {num(pg['clicks_expected'])}",
        ])
    return rows


LEVEL_HEADERS = ["Load", "req/s", "p50 ms", "p95 ms", "p99 ms", "Errors", "Not rate-limited", "Active conns avg / max", "Lock-wait samples",
                 "Dead tuples rate_limits", "Dead tuples clicks", "Autovacuum runs", "WAL MB", "CPU API / Postgres", "Clicks saved / 302s"]


def build() -> str:
    results = load()
    findings = (HERE / "findings.html").read_text() if (HERE / "findings.html").exists() else "<p>Findings not written yet.</p>"
    sections = []

    # Throughput and p95 by load level, both modes.
    for key, title, unit in (("rps", "Requests per second by load", "requests per second"), ("p95_ms", "p95 latency by load", "p95 (ms)")):
        series = [(SHORT[m], MODES[m][1], [(u, results[m][l][key]) for l, u in LEVELS if l in results.get(m, {})])
                  for m in MODES if m in results]
        sections.append(f"<figure><figcaption>{title}</figcaption>"
                        f"{line_chart(title, series, 'concurrent users (log scale)', unit, [10, 100, 500, 1000], log_x=True)}</figure>")
    charts = "".join(sections)

    level_tables = "".join(
        f"<h3>{esc(MODES[m][0])}</h3>" + table(LEVEL_HEADERS, level_rows(results[m])) for m in MODES if m in results)

    # Run 4 over time.
    run4 = []
    for m in MODES:
        r = results.get(m, {}).get("run4-1000-users")
        if not r:
            continue
        tl = r["timeline"]
        run4.append(f"<h3>{esc(MODES[m][0])}</h3><div class='pair'>")
        run4.append("<figure><figcaption>Answers per second, each second (refused connections left out)</figcaption>" + line_chart(
            "req/s over 5 minutes", [("req/s", MODES[m][1], [(p["second"], p["requests"] - p["statuses"].get("0", 0)) for p in tl])], "seconds", "req/s",
            [0, 60, 120, 180, 240, 300]) + "</figure>")
        run4.append("<figure><figcaption>p95 latency, each second</figcaption>" + line_chart(
            "p95 over 5 minutes", [("p95", MODES[m][1], [(p["second"], p["p95"]) for p in tl])], "seconds", "ms",
            [0, 60, 120, 180, 240, 300]) + "</figure>")
        dead = r["postgres"].get("tables_timeline", [])
        if dead:
            run4.append("<figure><figcaption>Dead tuples (old row versions) waiting for vacuum</figcaption>" + line_chart(
                "dead tuples", [("rate_limits", MODES[m][1], [(p["t"], p.get("rate_limits", {}).get("dead")) for p in dead]),
                                ("clicks", MUTED, [(p["t"], p.get("clicks", {}).get("dead")) for p in dead])],
                "seconds", "dead tuples", [0, 60, 120, 180, 240, 300]) + "</figure>")
        run4.append("</div>")
        pg = r["postgres"]
        run4.append(f"<p class='note'>Autovacuum runs during the 5 minutes: rate_limits {pg['tables']['rate_limits']['autovacuum_runs']}, "
                    f"clicks {pg['tables']['clicks']['autovacuum_runs']} · rate_limits ended at {num(pg['tables']['rate_limits']['size_mb'], 1)} MB, "
                    f"clicks at {num(pg['tables']['clicks']['size_mb'], 1)} MB · {num(pg['wal_mb'])} MB of WAL written · "
                    f"top waits: {esc(', '.join(f'{k} ({v})' for k, v in list(pg['waits'].items())[:5]))}</p>")

    # Run 2 and run 5.
    special = []
    for m in MODES:
        r2, r5 = results.get(m, {}).get("run2-hot-row"), results.get(m, {}).get("run5-burst")
        rows = []
        if r2:
            pg = r2["postgres"]
            rows.append(["Run 2 · 100 users, one IP, one link", num(r2["rps"]), num(r2["p95_ms"], 1), statuses(r2),
                         f"{num(pg['lock_wait_samples'])} (max {pg['lock_waiters_max']} at once)", esc(", ".join(f"{k} {v}" for k, v in list(pg["waits"].items())[:4]))])
        if r5:
            b = r5["burst"]
            rows.append(["Run 5 · burst at :58–:02 from one IP", num(r5["rps"]), num(r5["p95_ms"], 1), statuses(r5),
                         f"{num(b['allowed_before_00'])} before :00 + {num(b['allowed_after_00'])} after = <b>{num(b['allowed_in_4_seconds'])}</b> allowed in 4 s (limit {b['limit']}/min)", ""])
        if rows:
            special.append(f"<h3>{esc(MODES[m][0])}</h3>" + table(["Run", "req/s", "p95 ms", "Answers", "Lock waits / burst", "Top waits"], rows))

    # The two experiments for Q4 and Q5, next to the plain 100-user runs.
    experiments = [
        ("Postgres only", results.get("postgres", {}).get("level-100-users")),
        ("rate_limits UNLOGGED (Q4)", results.get("postgres", {}).get("q4-unlogged-100-users")),
        ("Only the limiter in Redis (Q5)", results.get("postgres", {}).get("q5-limiter-in-redis-100-users")),
        ("Limiter, cache and click queue in Redis", results.get("redis", {}).get("level-100-users")),
    ]
    exp_rows = [[name, num(r["rps"]), num(r["p50_ms"], 1), num(r["p95_ms"], 1),
                 num(r["postgres"]["commits"] / r["requests"], 2), num(r["postgres"]["wal_mb"] * 1024 / r["requests"], 2),
                 f"{num(r['postgres']['cpu_avg_percent'].get('postgres', 0))}%"] for name, r in experiments if r]
    exp_table = table(["100 users, 60 s", "req/s", "p50 ms", "p95 ms", "Commits per redirect", "WAL KB per redirect", "Postgres CPU"], exp_rows)

    # Before and after the three rate-limit fixes (sliding window, counted skips, bigger Redis pool).
    fix_rows = []
    for m in MODES:
        for before, after, what in (("run4-1000-users", "after-run4-1000-users", "1,000 users · 5 min"),
                                    ("run5-burst", "after-run5-burst", "burst :58–:02, one IP")):
            for when, label in (("before", before), ("after", after)):
                r = results.get(m, {}).get(label)
                if not r:
                    continue
                burst = r.get("burst")
                fix_rows.append([f"{SHORT[m]} · {what} · <b>{when}</b>", num(r["rps"]), num(r["p50_ms"], 1), num(r["p95_ms"], 1),
                                 num(r["p99_ms"], 1), skipped(r),
                                 f"{num(burst['allowed_in_4_seconds'])} of {burst['limit']}/min" if burst else "—"])
    fix_table = table(["Run", "req/s", "p50 ms", "p95 ms", "p99 ms", "Not rate-limited", "Allowed in the 4 s burst"], fix_rows)

    extra = []
    for m in MODES:
        r = results.get(m, {}).get("one-process-100-users")
        if r:
            pg = r["postgres"]
            extra.append(f"<li>{esc(MODES[m][0])}, <b>one</b> uvicorn process, 100 users: {num(r['rps'])} req/s, p95 {num(r['p95_ms'], 1)} ms, "
                         f"CPU API {num(pg['cpu_avg_percent'].get('api', 0))}% (one core) / Postgres {num(pg['cpu_avg_percent'].get('postgres', 0))}%.</li>")

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Snip load-test report · Module 2 scaling lab</title>
<style>
  body {{ font: 15px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; color: {INK}; margin: 0; background: #fff; }}
  main {{ max-width: 1080px; margin: 0 auto; padding: 40px 24px 80px; }}
  h1 {{ font-size: 28px; margin: 0 0 4px; }} h2 {{ font-size: 20px; margin: 44px 0 8px; border-top: 1px solid {GRID}; padding-top: 24px; }}
  h3 {{ font-size: 15px; margin: 20px 0 8px; }} .sub, .note, figcaption {{ color: {MUTED}; }} .note {{ font-size: 13px; }}
  .scroll {{ overflow-x: auto; }} table {{ border-collapse: collapse; font-size: 13px; width: 100%; }}
  td:first-child {{ white-space: nowrap; }}
  th, td {{ padding: 6px 8px; border-bottom: 1px solid {GRID}; text-align: left; vertical-align: top; }}
  th {{ color: {MUTED}; font-weight: 600; background: #f9fafb; }} .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  figure {{ margin: 16px 0; }} figcaption {{ font-size: 13px; font-weight: 600; margin-bottom: 4px; }}
  .chart {{ width: 100%; max-width: 640px; height: auto; }} .tick {{ font-size: 11px; fill: {MUTED}; }} .axis {{ font-size: 12px; fill: {MUTED}; }}
  .label {{ font-size: 12px; fill: {INK}; }} .pair {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 8px 24px; }}
  .box {{ background: #f9fafb; border: 1px solid {GRID}; border-radius: 10px; padding: 14px 18px; }}
  code {{ font-size: 13px; background: #f3f4f6; padding: 1px 4px; border-radius: 4px; }}
</style></head><body><main>
{findings}
<h2>The numbers</h2>
<div class="pair">{charts}</div>
<h3 style="margin-top:8px">At each load level</h3>
<p class="note">Errors: connections refused or dropped (status 0). At 500 and 1,000 users all of them happened in the first second, while every user
connected at once (macOS queues at most 128 waiting connections); none after. Not rate-limited: redirects whose limit check timed out and were let through (from the API log).
Lock-wait samples: the number of connections seen waiting for a row lock, summed over the samples taken every 0.5 s.
CPU in % of one core (macOS averages it over a few seconds). "Clicks saved / 302s" is AC9: one click row for every redirect.</p>
{level_tables}
<h2>Run 4 · 1,000 users for 5 minutes</h2>
{''.join(run4)}
<h2>Runs 2 and 5 · the hot row and the burst</h2>
{''.join(special)}
<h2>Before and after the fixes, per run</h2>
<p class="note">Same runs, after the three fixes: a sliding window, skipped checks counted and logged once a second, and a Redis pool of 500 connections
per process that waits up to 100 ms for a free one.</p>
{fix_table}
<h2>Q4 and Q5 · what each change is worth</h2>
{exp_table}
<h2>One process vs four</h2><ul>{''.join(extra) or '<li>—</li>'}</ul>
<p class="note">Made by loadtest/report.py from loadtest/results/. Rerun: <code>sh loadtest/run_all.sh postgres</code>, then this script.</p>
</main></body></html>"""


if __name__ == "__main__":
    (HERE / "report.html").write_text(build())
    print(f"wrote {HERE / 'report.html'}")
