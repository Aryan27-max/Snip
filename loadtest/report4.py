"""Builds loadtest/module4.html from loadtest/results/: the Module 4 lab report the PRD asks for (AC24, PRD v1.2
section 19, "re-run and break it"). It shows redirect p95 and the click queue's depth under the Module 2 load
(run 4: 1,000 users for 5 minutes) on all three builds, and what happened in each failure drill.

    .venv/bin/python loadtest/report4.py

One self-contained page that opens offline and prints. The charts are SVG drawn here. A small script adds the
hover readout (a crosshair and the values under it), and every chart has "Show as table" with all its numbers.
The colours, light and dark, were checked for colour blindness and contrast. The written findings are in
findings4.html next to this file (written after looking at the numbers), as findings.html is for report.html.
"""

import json
import math
from pathlib import Path

from report import esc, nice_max, num, table  # the Module 2 report's helpers

HERE = Path(__file__).parent
RESULTS = HERE / "results"
M4 = RESULTS / "module4"

# Run 4 on each build, oldest first: (colour, name, what it is, result file). Indigo and amber are report.py's.
BUILDS = [
    ("m2", "Module 2", "Postgres only: each redirect writes its click", RESULTS / "postgres" / "after-run4-1000-users.json"),
    ("m3", "Module 3", "Redis limiter and link cache; clicks through a Redis Stream", RESULTS / "redis" / "after-run4-1000-users.json"),
    ("m4", "Module 4", "Clicks through Kafka; background work through RabbitMQ", M4 / "run4-1000-users.json"),
]

# The PRD's drills (section 19) in its order, with the two this build adds after the RabbitMQ one: our clicks go
# through Kafka, so "the local buffer fills and is re-published" is tested on Kafka.
DRILLS = [
    ("postgres", "Postgres down 60 s", "Postgres",
     "The switch in front of Postgres cut for 60 s (what <code>docker compose stop db</code> does to the app), "
     "200 redirects a second"),
    ("rabbitmq", "RabbitMQ down 60 s", "RabbitMQ",
     "The switch in front of RabbitMQ cut for 60 s, 200 redirects a second, a link edit every 5 s, two sign-in codes"),
    ("kafka", "Kafka down 60 s: the local buffer", "Kafka",
     "The lab's Kafka broker stopped for 60 s; 40 redirects a second, each on its own connection (2,400 clicks: "
     "they fit in the 4 API processes' buffers)"),
    ("overflow", "Kafka down 60 s: past the buffer", "Kafka",
     "The same at 200 redirects a second, with the buffers set back to their old 1,000 a process (Phase 25 made "
     "them 20,000, which holds all of it): 12,000 clicks for 4 × 1,000 places"),
    ("kill", "Kill a worker mid-batch", None,
     "<code>kill -9</code> the click writer five times while it works through a backlog"),
    ("mail", "Mail server down", "Mailpit",
     "The lab's Mailpit stopped for 12 minutes; 10 invites at the start, 10 more 6 minutes in; Retry at 12.5 min"),
    ("otp", "A sign-in code during an email blast", None,
     "500 digest emails queued, then a sign-in code asked for; once while the worker sends, once with it stopped"),
]

W = 640  # every chart's drawing width; it scales to the page
ROLES = ("m2", "m3", "m4", "ctx")  # colour roles: the three builds, and grey for context (what the rest is measured against)


def load(path: Path) -> dict | None:
    return json.loads(path.read_text()) if path.exists() else None


def fmt(v: float) -> str:
    """An axis or table number: whole numbers plain, others with one decimal."""
    return num(v) if float(v).is_integer() else num(v, 1)


def y_axis(top: float, whole: bool) -> tuple[float, float]:
    """A round top for the y axis and the step between its gridlines (4 or 5 steps). Counts get whole steps."""
    if top <= 0:
        return (4.0, 1.0) if whole else (1.0, 0.25)
    raw = top / 4
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw and not (whole and (m * power) % 1))
    return math.ceil(top / step - 1e-9) * step, step


def ticks(x0: float, x1: float) -> list[float]:
    """About six round values from x0 to x1, for the x axis."""
    step = nice_max((x1 - x0) / 6)
    x, out = -(-x0 // step) * step + 0.0, []  # + 0.0: never a "-0" tick
    while x <= x1 + 1e-9:
        out.append(x)
        x += step
    return out


def plot(title: str, xs: list, series: list, *, x_label: str, unit: str, bands=(), moments=(), bars: bool = False,
         x_ticks=None, height: int = 220, caption: str = "", width: int = W) -> str:
    """One chart. One y axis (never two), from 0. A recessive grid. 2px lines, or thin bars for counts of rare events.
    Grey bands show when something was down; dashed lines show moments (a kill, Retry). Two or more series get a
    legend and a name at each line's end; one series is named by the title. The hover readout uses data-chart.

    series: (name, colour role, values), the values lined up with xs, None where there's no value."""
    many = len(series) > 1
    room = 12 + 6.6 * max(len(name) for name, _, _ in series) if many and not bars else 14  # for the end names
    left, right, top, bottom = 52, width - room, 22, height - 30
    values = [v for _, _, vals in series for v in vals if v is not None]
    if not xs or not values:
        return "<p class='note'>No data.</p>"
    x0, x1 = min(xs), max(xs)
    y1, y_step = y_axis(max(values), whole=all(float(v).is_integer() for v in values))
    px = lambda x: left + (x - x0) / ((x1 - x0) or 1) * (right - left)
    py = lambda y: top + (1 - y / y1) * (bottom - top)
    svg = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(title)}" style="min-width: {width * 0.72:.0f}px">']
    for a, b, label in bands:
        a, b = max(a, x0), min(b, x1)
        svg.append(f'<rect class="band" x="{px(a):.1f}" y="{top}" width="{px(b) - px(a):.1f}" height="{bottom - top}"/>'
                   f'<text class="bandlabel" x="{(px(a) + px(b)) / 2:.1f}" y="{top - 7}" text-anchor="middle">{esc(label)}</text>')
    for i in range(round(y1 / y_step) + 1):
        y = y_step * i
        svg.append(f'<line class="grid" x1="{left}" x2="{right}" y1="{py(y):.1f}" y2="{py(y):.1f}"/>'
                   f'<text class="tick" x="{left - 6}" y="{py(y) + 4:.1f}" text-anchor="end">{fmt(y)}</text>')
    for x in x_ticks or ticks(x0, x1):
        svg.append(f'<text class="tick" x="{px(x):.1f}" y="{bottom + 16}" text-anchor="middle">{fmt(x)}</text>')
    svg.append(f'<text class="axis" x="{(left + right) / 2:.1f}" y="{height - 1}" text-anchor="middle">{esc(x_label)}</text>')
    for x, label in moments:
        near_end = px(x) > right - 80  # put the label on the left of its line there, inside the chart
        svg.append(f'<line class="moment" x1="{px(x):.1f}" x2="{px(x):.1f}" y1="{top}" y2="{bottom}"/>'
                   f'<text class="momentlabel" x="{px(x) + (-4 if near_end else 4):.1f}" y="{top + 11}" '
                   f'text-anchor="{"end" if near_end else "start"}">{esc(label)}</text>')
    ends = []
    if bars:
        width = max(1.5, min(5.0, (right - left) / max(len(xs), 1) * 0.8))
        for k, (name, role, vals) in enumerate(series):
            shift = (k - (len(series) - 1) / 2) * width
            for x, v in zip(xs, vals):
                if v:
                    svg.append(f'<rect class="f-{role}" x="{px(x) + shift - width / 2:.1f}" y="{py(v):.1f}" '
                               f'width="{width:.1f}" height="{bottom - py(v):.1f}" rx="1"/>')
    else:
        for name, role, vals in series:
            path, pen = [], "M"
            for x, v in zip(xs, vals):
                if v is None:
                    pen = "M"  # a gap: no reading here
                    continue
                path.append(f"{pen}{px(x):.1f},{py(v):.1f}")
                pen = "L"
            svg.append(f'<path class="line s-{role}" d="{" ".join(path)}"/>')
            last = next(((x, v) for x, v in zip(reversed(xs), reversed(vals)) if v is not None), None)
            if many and last:
                ends.append([py(last[1]) + 4, px(last[0]) + 6, name])
    ends.sort()
    for i in range(1, len(ends)):  # names at the line ends, nudged apart so they never overlap
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 13)
    svg += [f'<text class="label" x="{x:.1f}" y="{y:.1f}">{esc(name)}</text>' for y, x, name in ends]
    svg.append(f'<line class="cross" x1="0" x2="0" y1="{top}" y2="{bottom}" visibility="hidden"/>')
    svg += [f'<circle class="dot d-{role}" r="4" visibility="hidden"/>' for _, role, _ in series]
    svg.append("</svg>")
    legend = ("<div class='legend'>" + "".join(f"<span><i class='w-{role}'></i>{esc(name)}</span>" for name, role, _ in series)
              + "</div>") if many else ""
    # "xl": the hover box says "second 153"; "b": the plot's edges in the svg; "d": the x range and the y top
    data = {"x": [round(x, 2) for x in xs], "u": unit, "xl": x_label.split()[0],
            "b": [left, right, top, bottom], "d": [x0, x1, y1], "w": width,
            "s": [[name, role, [None if v is None else round(v, 1) for v in vals]] for name, role, vals in series]}
    head = [x_label] + [f"{name} ({unit})" if unit else name for name, _, _ in series]
    rows = [[fmt(round(x, 1))] + ["—" if vals[i] is None else fmt(round(vals[i], 1)) for _, _, vals in series]
            for i, x in enumerate(xs) if any(vals[i] is not None for _, _, vals in series)]
    return (f'<figure class="chart" data-chart="{esc(json.dumps(data))}"><figcaption>{esc(title)}</figcaption>{legend}'
            f'<div class="plotbox">{"".join(svg)}</div><div class="tip" hidden></div>' + (f'<p class="note">{caption}</p>' if caption else "")
            + f'<details><summary>Show as table</summary><div class="tablebox">{table(head, rows)}</div></details></figure>')


# ---------- small pieces ----------


def verdict(state: str) -> str:
    """A status always comes with its icon and its word, never as a colour alone."""
    icon, word = {"pass": ("✓", "Pass"), "fail": ("✗", "Fail"), "finding": ("⚠", "Finding"), "missing": ("…", "Not run yet")}[state]
    return f'<span class="verdict v-{state}"><b aria-hidden="true">{icon}</b> {word}</span>'


def tile(label: str, value: str, note: str, state: str | None = None) -> str:
    return (f'<div class="tile"><div class="tlabel">{esc(label)}</div><div class="tvalue">{value}</div>'
            f'<div class="tnote">{note}</div>{verdict(state) if state else ""}</div>')


def text(s: str) -> str:
    """Escaped, with `code` in backticks shown as code (the drills write their notes that way)."""
    parts = esc(s).split("`")
    return "".join(f"<code>{p}</code>" if i % 2 else p for i, p in enumerate(parts))


def checks_list(d: dict) -> str:
    return "<ul class='checks'>" + "".join(
        f"<li>{verdict('pass' if c['ok'] else 'fail')} <b>{text(c['check'])}.</b> {text(c['seen'])}</li>" for c in d["checks"]) + "</ul>"


def minutes(seconds: float) -> str:
    return f"{int(seconds // 60)}:{int(seconds % 60):02}"


def answered_by(d: dict, warm: int):
    """How many redirects had been answered (302) by drill time t, the warm-up's included."""
    per = {p["second"]: p["requests"] - p.get("not_302", 0) for p in d["timeline"]}
    return lambda t: warm + sum(n for s, n in per.items() if s + 1 <= t)


def outage(d: dict) -> tuple:
    """(down at, up at) in drill seconds, from the drill's first two marks."""
    return d["marks"][0]["t"], d["marks"][1]["t"]


def p95_chart(d: dict, service: str | None) -> str:
    xs = [p["second"] for p in d["timeline"]]
    bands = [(*outage(d), f"{service} down")] if service else []
    return plot("Redirect p95, each second", xs, [("p95", "m4", [p["p95"] for p in d["timeline"]])],
                x_label="second of the drill", unit="ms", bands=bands)


def clicks_chart(d: dict, service: str) -> str:
    """Redirects answered against clicks saved, both counted from the start: the gap is clicks on their way."""
    readings = [r for r in d["readings"] if r["t"] >= 0]
    by = answered_by(d, d.get("warm_up", {}).get("302", 0))
    xs = [r["t"] for r in readings]
    return plot("Redirects answered and clicks saved, since the start", xs,
                [("Redirects answered", "ctx", [by(t) for t in xs]), ("Clicks saved", "m4", [r["clicks"] for r in readings])],
                x_label="second of the drill", unit="clicks", bands=[(*outage(d), f"{service} down")])


# ---------- run 4 on the three builds ----------


def run4_table(runs: dict) -> str:
    """One row per measure, one column per build: the three side by side."""
    present = [(role, name, what, runs[role]) for role, name, what, _ in BUILDS if role in runs]

    def queue(role: str, r: dict) -> str:
        if "queue" in r:
            return f"{num(r['queue']['drained_after_load_s'], 1)} s"
        drained = r["postgres"].get("queue_drained_in_s")
        return f"{num(drained, 1)} s" if role == "m3" and drained else "no queue: written during the redirect"

    def cpu(r: dict, key: str) -> str:
        value = r["postgres"]["cpu_avg_percent"].get(key)
        return "—" if value is None else f"{value}%"

    measures = [
        ("Redirects a second", lambda role, r: num(r["rps"])),
        ("p50 / p95 / p99 (ms)", lambda role, r: f"{num(r['p50_ms'], 1)} / <b>{num(r['p95_ms'], 1)}</b> / {num(r['p99_ms'], 1)}"),
        ("Refused in the first second", lambda role, r: num(r["statuses"].get("0", 0))),
        ("Postgres busy connections, avg / max", lambda role, r: f"{num(r['postgres']['active_avg'], 1)} / {r['postgres']['active_max']}"),
        ("Postgres WAL written", lambda role, r: f"{num(r['postgres']['wal_mb'])} MB"),
        ("CPU: API (4 processes)", lambda role, r: cpu(r, "api")),
        ("CPU: Postgres · Redis · Kafka · worker", lambda role, r: " · ".join(cpu(r, k) for k in ("postgres", "redis", "kafka", "worker"))),
        ("Clicks saved of the redirects", lambda role, r: f"{num(r['postgres']['clicks_saved'])} of {num(r['postgres']['clicks_expected'])}"),
        ("Clicks lost (from the API's log)", lambda role, r: num(r["logs"]["api"].get("clicks_lost", 0)) if "logs" in r else "not counted"),
        ("Click queue empty after the load", queue),
    ]
    head = ["Measure"] + [f"{name}" for _, name, _, _ in present]
    rows = [["<span class='muted'>What it is</span>"] + [f"<span class='muted'>{esc(what)}</span>" for _, _, what, _ in present]]
    rows += [[esc(label)] + [value(role, r) for role, _, _, r in present] for label, value in measures]
    return f"<div class='builds scroll'>{table(head, rows, numeric_from=99)}</div>"  # text and numbers mixed: all left-aligned


def run4_section(runs: dict) -> str:
    present = [(role, name, runs[role]) for role, name, _, _ in BUILDS if role in runs]
    seconds = list(range(1, 299))  # the first second (1,000 users connecting at once) and the last are left out

    def each_second(r, value):
        per = {p["second"]: value(p) for p in r["timeline"]}
        return [per.get(s) for s in seconds]

    p95 = plot("Redirect p95, each second", seconds, [(name, role, each_second(r, lambda p: p["p95"])) for role, name, r in present],
               x_label="second of the run", unit="ms", x_ticks=[0, 60, 120, 180, 240, 300],
               caption="The first second is left out: 1,000 users connect at once and macOS queues at most 128 of them.")
    rps = plot("Redirects answered, each second", seconds,
               [(name, role, each_second(r, lambda p: p["requests"] - p["statuses"].get("0", 0))) for role, name, r in present],
               x_label="second of the run", unit="redirects", x_ticks=[0, 60, 120, 180, 240, 300])
    parts = [f"<div class='pair'>{p95}{rps}</div>"]
    m4 = runs.get("m4")
    if m4:
        q = m4["queue"]["timeline"]
        xs = [p["t"] for p in q]
        waiting = plot("Module 4: clicks waiting in Kafka", xs, [("Clicks waiting", "m4", [p["waiting"] for p in q])],
                       x_label="second of the run", unit="clicks", moments=[(m4["seconds"], "load stops")],
                       x_ticks=[0, 60, 120, 180, 240, 300])
        during = [p for p in q if p["t"] <= m4["seconds"]]  # while the load ran (after it, both drop to 0)
        flow = plot("Module 4: clicks arriving and saved, each second", [p["t"] for p in during],
                    [("Arriving", "ctx", [p["in_per_s"] for p in during]), ("Saved", "m4", [p["saved_per_s"] for p in during])],
                    x_label="second of the run", unit="clicks/s", x_ticks=[0, 60, 120, 180, 240, 300])
        parts.append(f"<div class='pair'>{waiting}{flow}</div>")
        lost_per = {p["second"]: p for p in m4["logs"]["api_per_second"]}
        per = {p["second"]: p["p95"] for p in m4["timeline"]}
        # One above the other, on the same seconds, so a spike in one lines up with the other.
        lost_any = m4["logs"]["api"].get("clicks_lost", 0) > 0
        parts.append(f"<h3 id='lost'>{'Where the lost clicks came from' if lost_any else 'Slow Kafka sends, and no lost clicks'}</h3>"
                     "<div class='stack'>"
                     + plot("Module 4: redirect p95, each second", seconds, [("p95", "m4", [per.get(s) for s in seconds])],
                            x_label="second of the run", unit="ms", x_ticks=[0, 60, 120, 180, 240, 300], height=180, width=900)
                     + plot("Module 4: clicks lost, and Kafka sends that waited over 200 ms, each second", seconds,
                            [("Clicks lost", "m4", [lost_per.get(s, {}).get("clicks_lost", 0) for s in seconds]),
                             ("Sends over 200 ms", "ctx", [lost_per.get(s, {}).get("kafka_sends_failed", 0) for s in seconds])],
                            x_label="second of the run", unit="", bars=True, x_ticks=[0, 60, 120, 180, 240, 300], height=180, width=900,
                            caption="From the API's log. Each process logs a send that waited more than 200 ms for Kafka's "
                                    "confirmation, and each click its full buffer had no room for.")
                     + "</div>")
    return run4_table(runs) + "".join(parts)


# ---------- the drills ----------


def run4_checks(m4: dict, m2: dict | None) -> dict:
    """Run 4 judged like a drill: the PRD's two expectations for it, and the NFR's "never lose an event"."""
    q, pg, lost = m4["queue"], m4["postgres"], m4["logs"]["api"].get("clicks_lost", 0)  # absent when none
    before = f" (Module 2: p95 {num(m2['p95_ms'])} ms, at most {m2['postgres']['active_max']})" if m2 else ""
    checks = [
        {"check": "Redirect p95 no longer tied to Postgres writes", "ok": pg["active_max"] <= 2,
         "seen": f"p95 {num(m4['p95_ms'], 1)} ms at {num(m4['rps'])} redirects a second, with at most {pg['active_max']} "
                 f"busy Postgres connection{before}"},
        {"check": "The click queue's depth rose and drained", "ok": q["max_waiting"] > 0 and q["drained_after_load_s"] is not None,
         "seen": f"up to {num(q['max_waiting'])} clicks waited in Kafka (at {num(q['max_waiting_at_s'])} s); the queue was empty "
                 f"{num(q['drained_after_load_s'], 1)} s after the load stopped"},
        {"check": "No click was lost (the NFR: never lose an event)", "ok": lost == 0,
         "seen": (f"{num(lost)} clicks ({lost / pg['clicks_expected']:.2%}) were logged as lost: full click buffers" if lost else
                  f"none: {num(pg['clicks_saved'])} saved of {num(pg['clicks_expected'])}. "
                  f"{num(m4['logs']['api'].get('kafka_sends_failed', 0))} sends waited over 200 ms for Kafka; their clicks "
                  "went to the buffer and were sent again")},
    ]
    return {"checks": checks, "verdict": "pass" if all(c["ok"] for c in checks) else "fail"}


def summary_row(key: str, d: dict | None, run4: dict | None) -> tuple[str, str]:
    """(what happened, verdict) for the drills table: each check's claim, ✓ or ✗ (the numbers are in its section)."""
    if key == "run4":
        d = run4
    if not d:
        return "—", verdict("missing")
    seen = "<br>".join(f"{'✓' if c['ok'] else '✗'} {text(c['check'])}." for c in d["checks"])  # the claims; numbers below
    return seen, verdict(d["verdict"])


def first_run_note(key: str, drills: dict) -> str:
    return (f"<br><span class='muted'>The first run failed: it found a bug, <a href='#{key}'>now fixed</a>.</span>"
            if f"{key}-before-fix" in drills else "")


def drills_table(drills: dict, run4: dict | None) -> str:
    rows = []
    what, state = summary_row("run4", None, run4)
    rows.append(["<b><a href='#run4'>Same load as Module 2 run 4</a></b>", "1,000 users for 5 minutes, as in Module 2",
                 "Redirect p95 no longer tied to Postgres writes; the click queue's depth rises and drains.", what, state])
    for key, title, _, how in DRILLS:
        d = drills.get(key)
        what, state = summary_row(key, d, run4)
        what += first_run_note(key, drills)
        expected = text(d["expected"]) if d else ""
        rows.append([f"<b><a href='#{key}'>{esc(title)}</a></b>", how, expected, what, state])
    return f"<div class='drills scroll'>{table(['Drill', 'How', 'Expected (PRD)', 'What happened', 'Verdict'], rows, numeric_from=9)}</div>"


def spread_note(d: dict) -> str:
    """What each API process's buffer sent when Kafka came back: how the visits spread over the processes."""
    sizes = sorted(d.get("flushes") or [], reverse=True)
    if not sizes:
        return ""
    room = d.get("buffer_per_process", 1000)
    held = ", ".join(f"{num(n)}{' (full)' if n >= room else ''}" for n in sizes)
    return (f"<p><b>How the clicks spread.</b> When Kafka came back, the API processes' buffers sent {held} clicks. "
            f"Each process has room for {num(room)}, {num(room * d.get('api_processes', 4))} in all, but the visits don't "
            "split evenly over the processes, even with one connection for each visit.</p>")


def outage_section(key: str, title: str, service: str, d: dict) -> str:
    second = clicks_chart(d, service) if key != "rabbitmq" else events_chart(d)
    warm = d.get("warm_up", {}).get("302", 0)
    note = (f"<p class='note'>The click counts include the {num(warm)} redirects that warm the cache just before the "
            "drill starts: their clicks go the same way as the rest.</p>") if warm and key != "rabbitmq" else ""
    return f"<div class='pair'>{p95_chart(d, service)}{second}</div>{note}"


def events_chart(d: dict) -> str:
    """Link edits saved against audit rows written, both counted from the start: the gap is events on their way."""
    readings = [r for r in d["readings"] if r["t"] >= 0]
    xs = [r["t"] for r in readings]
    edits = sorted(e["t"] for e in d["edits"] if e["status"] == 200)
    return plot("Link edits saved and audit rows written, since the start", xs,
                [("Edits saved", "ctx", [sum(1 for t in edits if t <= x) for x in xs]),
                 ("Audit rows", "m4", [r["audit"] for r in readings])],
                x_label="second of the drill", unit="events", bands=[(*outage(d), "RabbitMQ down")])


def rabbitmq_before(d: dict) -> str:
    """The first run, before the fix: kept as found."""
    last = d["readings"][-1]
    queues = ", ".join(f"{name} {n}" for name, n in sorted((last["queues"] or {}).items()))
    return (f"<div class='box'><p>{verdict(d['verdict'])} <b>The first run, before the fix.</b> After RabbitMQ came back the "
            f"outbox was published again, but the worker never consumed another message. At the end, messages waited with "
            f"nobody to take them: {esc(queues)}.</p>"
            "<p><b>Why.</b> The worker's consumers got their queue with <code>get_queue(name, ensure=False)</code>, which "
            "aio_pika's robust channel doesn't remember. After a reconnect it reopened the channel without the consumer. "
            "They now use a passive <code>declare_queue</code> (services/messaging/rabbit.py), and tests/messaging/test_rabbit_outage.py cuts "
            "and restores RabbitMQ under a consumer to keep it that way. The run below is after the fix.</p>"
            + events_chart(d) + f"<p>Its checks:</p>{checks_list(d)}</div>")


def kafka_before(d: dict) -> str:
    """The first Kafka run, before the fix: kept as found."""
    ok = d["warm_up"].get("302", 0) + sum(p["requests"] - p.get("not_302", 0) for p in d["timeline"])
    lost, saved = d["logs"]["api"]["clicks_lost"], d["saved"]["rows"]
    return (f"<div class='box'><p>{verdict(d['verdict'])} <b>The first run, before the fix.</b> Of {num(ok)} clicks, "
            f"{num(saved)} were saved, {num(lost)} were logged as lost, and {num(ok - saved - lost)} were still in a full "
            "buffer at the end. Two causes, one in the app and one in the drill:</p><ol>"
            "<li><b>The app.</b> After Kafka came back, one API process never sent another click. Its producer numbers "
            "each batch (the idempotent producer: a retried send isn't stored twice). While the topic had no leader, "
            "aiokafka 0.15 gave up on the batches waiting for it, but had already numbered them, so Kafka refused every "
            "later batch with <code>OutOfOrderSequenceNumber</code>, and aiokafka never starts the numbering again. Now "
            "the API replaces a producer Kafka refuses for good (<code>BROKEN</code> in services/messaging/kafka.py), and two tests "
            "in tests/links/test_click_stream.py keep it that way.</li>"
            "<li><b>The drill.</b> Its visits shared one keep-alive connection, like one visitor clicking 40 times a "
            "second. The kernel gives each connection to one API process, so nearly every click went to one buffer of "
            "1,000, which filled during the outage. Separate visitors come on separate connections: the run below "
            "opens one for each visit.</li></ol>"
            + clicks_chart(d, "Kafka") + f"<p>Its checks:</p>{checks_list(d)}</div>")


def mail_before(d: dict) -> str:
    """The first mail run, before the fix: kept as found."""
    a = {to: h for to, h in d["history"].items() if to.startswith("drill-a")}
    stuck = sorted(to.split("@")[0] for to, h in a.items() if h[-1]["status"] != "sent")
    per = d.get("mailpit") or {}  # emails in Mailpit for each address
    delivered = (f" Mailpit had exactly one email for each of the {len(per)} people." if per and set(per.values()) == {1}
                 else "")
    return (f"<div class='box'><p>{verdict(d['verdict'])} <b>The first run, before the fix.</b> Every email was tried at "
            "+10 s, +1 min and +10 min, batch A waited in the dead-letter queue, batch B got through, and nothing was "
            f"sent twice.{delivered} But after Retry, {len(a) - len(stuck)} of batch A's {len(a)} showed as sent: "
            f"{esc(', '.join(stuck))} was delivered (its row kept the mail server's <code>250 OK</code>) yet showed as "
            "<i>queued</i>, with 0 tries.</p><p><b>The app.</b> Retry moves the emails back into email.send first and "
            "resets their rows to <i>queued</i> after. The worker took the first one at once, sent it and wrote "
            "<i>sent</i> in between, and the reset overwrote that. Now Retry resets only rows that are still "
            "<i>failed</i> (<code>retry_failed</code> in services/notify/email_worker.py), and "
            "<code>test_retry_never_overwrites_what_the_worker_already_wrote</code> in tests/notify/test_emails.py keeps it "
            "that way.</p></div>")


BEFORE = {"rabbitmq": rabbitmq_before, "kafka": kafka_before, "mail": mail_before}  # first run found a bug, now fixed


def kill_section(d: dict) -> str:
    rows = [[f"#{m['kill']}", num(m["worker_started_s"], 1), num(m["t"], 1), num(m.get("watched_s", 0), 2), num(m["saved"]),
             num(m["acknowledged"]), num(m["saved_not_acknowledged"]), num(m["waiting"])] for m in d["kills"]]
    s = d["saved"]
    return (f"<p>{num(d['backlog'])} clicks waited in Kafka before the first start. At the end: <b>{num(s['rows'])} rows, "
            f"{num(s['event_ids'])} distinct event ids</b>. A batch saved but not acknowledged is read again by the next run "
            "and saved once: the second insert of each click finds its event id already there.</p>"
            "<p class='note'>The kills land later than the 2,000, 4,000 … the drill aims for: the worker saves 4,000 to 6,000 "
            "clicks a second, faster than the drill's schedule, and each kill first waits for Postgres and Kafka to agree. "
            "The table shows where each one landed.</p>"
            + "<div class='scroll'>" + table(["Kill", "That run started at (s)", "Killed at (s)", "Caught within (s)", "Saved",
                                              "Acknowledged in Kafka", "Saved, not acknowledged: read again",
                                              "Still waiting in Kafka"], rows) + "</div>")


def otp_section(d: dict) -> str:
    live, queued = d["rounds"]
    key = "digests_sent_before_the_code_was_queued"
    after = live["emails_sent"] - live["otp_position"]  # digests that were waiting and went after the code
    tiles = (tile("With the worker sending", f"email {num(live['otp_position'])} of {num(live['emails_sent'])}",
                  f"{num(live[key])} digests had gone when the code's email was queued; it went out "
                  f"{num(live['otp_sent_after_s'], 2)} s later, ahead of the {num(after)} still waiting")
             + tile("With everything waiting together", f"email {num(queued['otp_position'])} of {num(queued['emails_sent'])}",
                    f"sent {num(queued['otp_sent_after_s'], 2)} s after it was queued (when the worker started); "
                    f"the 500 digests took {num(queued['blast_finished_after_s'], 1)} s"))
    rows = [[r["variant"], num(r["blast_queued_in_s"], 2), num(r[key]), f"{num(r['otp_position'])} of {num(r['emails_sent'])}",
             num(r["otp_sent_after_s"], 2), num(r["blast_finished_after_s"], 1)] for r in d["rounds"]]
    return (f"<div class='tiles two'>{tiles}</div>"
            + "<div class='scroll'>" + table(["Round", "500 digests queued in (s)", "Digests sent before the code was queued",
                                              "The code's place", "Code sent after (s)", "All sent after (s)"], rows) + "</div>")


def mail_chart(d: dict) -> str:
    """Every try of every invite email, one row per email: a ring for a try that failed, a dot when it was sent."""
    history = d["history"]
    emails = sorted(history)
    if not emails:
        return "<p class='note'>No data.</p>"
    short = {e: e.split("@")[0].split("-")[1].upper() for e in emails}  # drill-a01-1745@… → A01
    left, right, top, row = 46, W - 14, 26, 13
    bottom = top + row * len(emails)
    height = bottom + 32
    end = max(step["t"] for h in history.values() for step in h)
    x1 = max(19.0, end / 60 + 0.5)
    px = lambda m: left + m / x1 * (right - left)
    marks = {m["what"]: m["t"] / 60 for m in d["marks"]}
    down = next((t for w, t in marks.items() if w.startswith("Mailpit stopped")), 0)
    up = next((t for w, t in marks.items() if w.startswith("Mailpit started")), x1)
    retry = next((t for w, t in marks.items() if w.startswith("Retry")), None)
    svg = [f'<svg viewBox="0 0 {W} {height}" role="img" aria-label="Every try of every invite email" style="min-width: {W * 0.72:.0f}px">',
           f'<rect class="band" x="{px(down):.1f}" y="{top}" width="{px(up) - px(down):.1f}" height="{bottom - top}"/>',
           f'<text class="bandlabel" x="{(px(down) + px(up)) / 2:.1f}" y="{top - 8}" text-anchor="middle">Mailpit down</text>']
    for m in ticks(0, x1):
        svg.append(f'<line class="grid" x1="{px(m):.1f}" x2="{px(m):.1f}" y1="{top}" y2="{bottom}"/>'
                   f'<text class="tick" x="{px(m):.1f}" y="{bottom + 15}" text-anchor="middle">{fmt(m)}</text>')
    svg.append(f'<text class="axis" x="{(left + right) / 2:.1f}" y="{height - 1}" text-anchor="middle">minute of the drill</text>')
    if retry is not None:
        svg.append(f'<line class="moment" x1="{px(retry):.1f}" x2="{px(retry):.1f}" y1="{top}" y2="{bottom}"/>'
                   f'<text class="momentlabel" x="{px(retry) + 4:.1f}" y="{top + 10}">Retry</text>')
    words = {"retrying": "failed; tried again later", "failed": "failed for good: moved to email.send.dlq", "sent": "sent"}
    table_rows = []
    for i, email in enumerate(emails):
        y = top + row * i + row / 2
        svg.append(f'<text class="tick" x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">{short[email]}</text>')
        for step in history[email]:
            if step["status"] not in words:
                continue
            note = f"{short[email]} · try {step['attempts']} at {minutes(step['t'])} · {words[step['status']]}"
            kind = "try-sent" if step["status"] == "sent" else "try-failed"
            svg.append(f'<circle class="{kind}" cx="{px(step["t"] / 60):.1f}" cy="{y:.1f}" r="4" tabindex="0" '
                       f'data-tip="{esc(note)}"><title>{esc(note)}</title></circle>')
            table_rows.append([short[email], str(step["attempts"]), minutes(step["t"]), esc(words[step["status"]])])
    split = next((i for i, e in enumerate(emails) if short[e].startswith("B")), None)
    if split:
        svg.append(f'<line class="grid" x1="{left}" x2="{right}" y1="{top + row * split:.1f}" y2="{top + row * split:.1f}"/>')
    svg.append("</svg>")
    return ("<figure class='chart'><figcaption>Every try of every invite email</figcaption>"
            "<div class='legend'><span><svg viewBox='0 0 10 10' class='key'><circle class='try-failed' cx='5' cy='5' r='4'/>"
            "</svg>a try that failed</span><span><svg viewBox='0 0 10 10' class='key'><circle class='try-sent' cx='5' cy='5' "
            "r='4'/></svg>sent</span></div><div class='plotbox'>" + "".join(svg) + "</div><div class='tip' hidden></div>"
            + f"<details><summary>Show as table</summary><div class='tablebox'>"
              f"{table(['Email', 'Try', 'At (min:s)', 'What happened'], table_rows, numeric_from=1)}</div></details></figure>")


def drill_section(key: str, title: str, service: str | None, drills: dict) -> str:
    d = drills.get(key)
    head = f"<h3 id='{key}'>{esc(title)} {verdict(d['verdict']) if d else verdict('missing')}</h3>"
    if not d:
        return head + "<p class='note'>Not run yet: <code>loadtest/drills.py " + key + "</code>.</p>"
    body = [f"<p><b>How.</b> {text(d['how'])}</p><p><b>Expected (PRD).</b> {text(d['expected'])}</p>"]
    if (before := drills.get(f"{key}-before-fix")):
        body.append(BEFORE[key](before))
    body.append(checks_list(d))
    if key in ("kafka", "overflow"):
        body.append(spread_note(d))
    if key in ("postgres", "rabbitmq", "kafka", "overflow"):
        body.append(outage_section(key, title, service, d))
    elif key == "kill":
        body.append(kill_section(d))
    elif key == "otp":
        body.append(otp_section(d))
    elif key == "mail":
        body.append(mail_chart(d))
    if d.get("skipped_sends"):
        body.append(f"<p class='note'>{num(d['skipped_sends'])} planned redirects were skipped: the drill's computer fell "
                    "behind by more than a second.</p>")
    return head + "".join(body)


# ---------- the page ----------


SCRIPT = """
// The hover readout: a crosshair at the nearest point and a box with each series' value there.
(function () {
  const fmt = v => v == null ? "—" : Number(v).toLocaleString("en", {maximumFractionDigits: 1});
  const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const place = (fig, tip, x, y) => {
    const box = fig.getBoundingClientRect();
    tip.hidden = false;
    tip.style.left = (x + 14 + tip.offsetWidth > box.width ? x - 14 - tip.offsetWidth : x + 14) + "px";
    tip.style.top = y + "px";
  };
  for (const fig of document.querySelectorAll("[data-chart]")) {
    const d = JSON.parse(fig.dataset.chart), svg = fig.querySelector("svg"), tip = fig.querySelector(".tip");
    const cross = svg.querySelector(".cross"), dots = svg.querySelectorAll(".dot");
    const [l, r, t, b] = d.b, [x0, x1, y1] = d.d;
    const px = x => l + (x - x0) / ((x1 - x0) || 1) * (r - l), py = y => t + (1 - y / y1) * (b - t);
    const hide = () => { tip.hidden = true; cross.setAttribute("visibility", "hidden");
                         dots.forEach(c => c.setAttribute("visibility", "hidden")); };
    svg.addEventListener("pointerleave", hide);
    svg.addEventListener("pointermove", e => {
      const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse());
      if (p.x < l - 6 || p.x > r + 6) return hide();
      const x = x0 + (p.x - l) / (r - l) * (x1 - x0);
      let i = 0;
      d.x.forEach((v, j) => { if (Math.abs(v - x) < Math.abs(d.x[i] - x)) i = j; });
      const cx = px(d.x[i]);
      cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
      d.s.forEach(([, , vals], k) => {
        if (vals[i] == null) return dots[k].setAttribute("visibility", "hidden");
        dots[k].setAttribute("cx", cx); dots[k].setAttribute("cy", py(vals[i])); dots[k].setAttribute("visibility", "visible");
      });
      tip.innerHTML = `<b>${esc(d.xl)} ${fmt(d.x[i])}</b>` + d.s.map(([name, role, vals]) =>
        `<div><i class="w-${role}"></i>${esc(name)}: ${fmt(vals[i])}${vals[i] == null || !d.u ? "" : " " + esc(d.u)}</div>`).join("");
      const box = fig.getBoundingClientRect(), area = svg.getBoundingClientRect();
      place(fig, tip, area.left - box.left + cx / d.w * area.width, area.top - box.top + 8);
    });
  }
  // Marks with their own note (the mail drill's tries): on hover, or on focus from the keyboard.
  for (const mark of document.querySelectorAll("[data-tip]")) {
    const fig = mark.closest("figure"), tip = fig.querySelector(".tip");
    const show = () => {
      tip.textContent = mark.dataset.tip;
      const box = fig.getBoundingClientRect(), m = mark.getBoundingClientRect();
      place(fig, tip, m.left - box.left + m.width / 2, m.top - box.top - 34);
    };
    mark.addEventListener("pointerenter", show); mark.addEventListener("focus", show);
    mark.addEventListener("pointerleave", () => tip.hidden = true); mark.addEventListener("blur", () => tip.hidden = true);
  }
})();
"""

# Light, and dark chosen on its own (not flipped): each set checked for colour blindness (OKLab distance under
# protanopia, deuteranopia, tritanopia) and for contrast on its own background.
LIGHT = {"surface": "#ffffff", "ink": "#111827", "muted": "#6b7280", "grid": "#e5e7eb", "band": "#f3f4f6", "panel": "#f9fafb",
         "m2": "#4338ca", "m3": "#b45309", "m4": "#0f766e", "ctx": "#9ca3af", "good": "#15803d", "bad": "#b91c1c"}
DARK = {"surface": "#111827", "ink": "#f3f4f6", "muted": "#9ca3af", "grid": "#374151", "band": "#1f2937", "panel": "#1f2937",
        "m2": "#818cf8", "m3": "#f59e0b", "m4": "#2dd4bf", "ctx": "#6b7280", "good": "#4ade80", "bad": "#f87171"}


def css() -> str:
    def variables(colours: dict) -> str:
        return " ".join(f"--{k}: {v};" for k, v in colours.items())

    roles = " ".join(f".s-{r} {{ stroke: var(--{r}); }} .d-{r}, .f-{r} {{ fill: var(--{r}); }} .w-{r} {{ background: var(--{r}); }}"
                     for r in ROLES)
    return f"""
  :root {{ {variables(LIGHT)} color-scheme: light dark; }}
  @media (prefers-color-scheme: dark) {{ :root {{ {variables(DARK)} }} }}
  body {{ font: 15px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; color: var(--ink); background: var(--surface); margin: 0; }}
  main {{ max-width: 1120px; margin: 0 auto; padding: 40px 24px 80px; }}
  h1 {{ font-size: 28px; margin: 0 0 4px; }} h2 {{ font-size: 20px; margin: 44px 0 10px; border-top: 1px solid var(--grid); padding-top: 24px; }}
  h3 {{ font-size: 16px; margin: 32px 0 8px; }} a {{ color: inherit; }}
  .sub, .note, .muted, figcaption, .tnote, .tlabel {{ color: var(--muted); }} .note {{ font-size: 13px; }}
  .box {{ background: var(--panel); border: 1px solid var(--grid); border-radius: 10px; padding: 14px 18px; margin: 14px 0; }}
  pre {{ overflow-x: auto; background: var(--panel); border: 1px solid var(--grid); border-radius: 8px; padding: 10px 12px; }}
  pre code {{ border: 0; padding: 0; background: none; overflow-wrap: normal; }}
  code {{ overflow-wrap: anywhere; font-size: 13px; background: var(--panel); border: 1px solid var(--grid); padding: 0 4px; border-radius: 4px; }}
  .tiles {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(160px, 100%), 1fr)); gap: 12px; margin: 20px 0; }}
  .stack {{ display: grid; gap: 0; max-width: 900px; }} .builds td:first-child {{ width: 24%; }}
  .tiles.two {{ grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr)); }}
  .tile {{ border: 1px solid var(--grid); border-radius: 10px; padding: 12px 14px; }}
  .tlabel {{ font-size: 13px; }} .tvalue {{ font-size: 26px; font-weight: 650; margin: 2px 0; font-variant-numeric: tabular-nums; }}
  .tnote {{ font-size: 13px; margin-bottom: 4px; }}
  .verdict {{ font-size: 13px; font-weight: 600; white-space: nowrap; }} .verdict b {{ font-size: 14px; }}
  .v-pass b {{ color: var(--good); }} .v-fail b {{ color: var(--bad); }} .v-finding b, .v-missing b {{ color: var(--ink); }}
  h3 .verdict {{ margin-left: 8px; }}
  .checks {{ padding-left: 0; list-style: none; }} .checks li {{ margin: 6px 0; }}
  .findings {{ padding-left: 22px; }} .findings > li {{ margin: 10px 0; }} .findings p {{ margin: 6px 0; }}
  .findings ul {{ margin: 4px 0; padding-left: 20px; }} .findings ul li {{ margin: 4px 0; }}
  ul.notes {{ padding-left: 20px; }} ul.notes li {{ margin: 6px 0; }}
  .scroll {{ overflow-x: auto; }} table {{ border-collapse: collapse; font-size: 13px; width: 100%; }}
  th, td {{ padding: 6px 8px; border-bottom: 1px solid var(--grid); text-align: left; vertical-align: top; }}
  th {{ color: var(--muted); font-weight: 600; background: var(--panel); }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .drills td:nth-child(1) {{ width: 14%; }} .drills td:nth-child(2), .drills td:nth-child(3) {{ width: 19%; }}
  .pair {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(340px, 100%), 1fr)); gap: 8px 28px; }}
  .pair > *, .stack > * {{ min-width: 0; }} .plotbox {{ overflow-x: auto; }}
  figure.chart {{ position: relative; margin: 16px 0; }} .box figure.chart {{ max-width: 560px; }} figcaption {{ font-size: 13px; font-weight: 600; margin-bottom: 4px; }}
  figure.chart svg {{ width: 100%; height: auto; display: block; overflow: visible; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 12px; margin: 2px 0 4px; }}
  .legend i, .tip i {{ display: inline-block; width: 14px; height: 3px; border-radius: 2px; vertical-align: middle; margin-right: 6px; }}
  .legend .key {{ width: 10px; height: 10px; vertical-align: -1px; margin-right: 6px; overflow: visible; }}
  .grid {{ stroke: var(--grid); }} .tick {{ font-size: 11px; fill: var(--muted); }} .axis {{ font-size: 12px; fill: var(--muted); }}
  .band {{ fill: var(--band); }} .bandlabel, .momentlabel {{ font-size: 11px; fill: var(--muted); }}
  .moment {{ stroke: var(--muted); stroke-dasharray: 3 3; }}
  .line {{ fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }}
  .label {{ font-size: 12px; fill: var(--ink); }} .cross {{ stroke: var(--muted); }} .dot {{ stroke: var(--surface); stroke-width: 2; }}
  .try-failed {{ fill: var(--surface); stroke: var(--m4); stroke-width: 2; }} .try-sent {{ fill: var(--m4); stroke: var(--surface); stroke-width: 2; }}
  .try-failed:focus, .try-sent:focus {{ outline: none; stroke: var(--ink); }}
  .tip {{ position: absolute; z-index: 2; background: var(--surface); border: 1px solid var(--grid); border-radius: 8px;
          padding: 6px 10px; font-size: 12px; box-shadow: 0 2px 10px rgb(0 0 0 / 0.15); pointer-events: none; white-space: nowrap; }}
  details {{ margin-top: 4px; font-size: 13px; }} summary {{ cursor: pointer; color: var(--muted); }}
  .tablebox {{ max-height: 260px; overflow: auto; margin-top: 6px; }}
  @media print {{ details, .tip {{ display: none; }} }}
{roles}"""


def build() -> str:
    runs = {role: r for role, _, _, path in BUILDS if (r := load(path))}
    drills = {key: d for key, *_ in DRILLS if (d := load(M4 / f"drill-{key}.json"))}
    for key in BEFORE:
        if (before := load(M4 / f"drill-{key}-before-fix.json")):
            drills[f"{key}-before-fix"] = before
    findings = (HERE / "findings4.html").read_text() if (HERE / "findings4.html").exists() else "<p>Findings not written yet.</p>"
    m2, m3, m4 = runs.get("m2"), runs.get("m3"), runs.get("m4")
    run4 = run4_checks(m4, m2) if m4 else None
    ran = [d for d in [run4] + [drills.get(k) for k, *_ in DRILLS] if d]
    fixed = [name for key, name in (("rabbitmq", "RabbitMQ"), ("kafka", "Kafka"), ("mail", "email Retry"))
             if f"{key}-before-fix" in drills]
    tiles = ""
    if m4:
        lost, expected = m4["logs"]["api"].get("clicks_lost", 0), m4["postgres"]["clicks_expected"]
        tiles = "".join([
            tile("Redirect p95, Module 2 load", f"{num(m4['p95_ms'])} ms",
                 f"Module 2: {num(m2['p95_ms'])} ms · Module 3: {num(m3['p95_ms'])} ms" if m2 and m3 else ""),
            tile("Redirects a second", num(m4["rps"]), f"Module 2: {num(m2['rps'])} · Module 3: {num(m3['rps'])}" if m2 and m3 else ""),
            tile("Click queue at its deepest", f"{num(m4['queue']['max_waiting'])}",
                 f"clicks, at {num(m4['queue']['max_waiting_at_s'])} s; empty {num(m4['queue']['drained_after_load_s'], 1)} s after the load"),
            tile("Drills passed", f"{sum(d['verdict'] == 'pass' for d in ran)} of {1 + len(DRILLS)}",
                 f"run 4 and {len(DRILLS)} failure drills; after fixing the "
                 f"{', '.join(fixed[:-1]) + ' and ' + fixed[-1] if len(fixed) > 1 else fixed[0]} bugs the first runs found"
                 if fixed else f"run 4 and {len(DRILLS)} failure drills"),
            tile("Clicks lost under that load", num(lost), f"{lost / expected:.2%} of {num(expected)}: counted and logged, "
                 "but the NFR says never lose an event", "fail") if lost else
            tile("Clicks lost under that load", "0", f"all {num(expected)} saved (before the Phase 25 click fixes: "
                 "6,102 lost)", "pass"),
        ])
    sections = "".join(drill_section(key, title, service, drills) for key, title, service, _ in DRILLS)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Snip · Module 4 lab report</title>
<style>{css()}</style></head><body><main>
<h1>Snip · Module 4 lab report</h1>
<p class="sub">Re-run and break it (PRD v1.2 §19, AC24) · 22 Dec 2026, run 4 and the two Kafka drills again on 23 Dec after the click fixes · one MacBook (Apple M5, 10 cores, 16 GB) running
everything: the API (4 processes), the worker, Postgres, Redis, RabbitMQ, the lab's own Kafka and Mailpit</p>
<div class="tiles">{tiles}</div>
{findings}
<h2>Every drill at a glance</h2>
{drills_table(drills, run4)}
<h2 id="run4">Run 4 · the Module 2 load on three builds {verdict(run4["verdict"]) if run4 else ""}</h2>
{checks_list(run4) if run4 else ""}
<p class="note">1,000 users for 5 minutes against 1,000 links from many IPs (the Module 2 lab's run 4), on the same laptop.
Modules 2 and 3 are their runs after the Module 2 fixes; Module 4 adds Kafka for clicks and RabbitMQ for background work.
CPU is the average over the run in % of one core (10 cores = 1,000%).</p>
{run4_section(runs)}
<h2>Each drill</h2>
<p class="note">Each drill starts its own API (4 processes, as in run 4) and worker on the lab copies. The app reaches Postgres and
RabbitMQ through cut-off switches, which drop every open connection and refuse new ones, as stopping a container does. Kafka
and Mailpit are the lab's own, stopped and started for real. Grey bands show when something was down.</p>
{sections}
<h2>How to run it again</h2>
<div class="box"><p>Start the lab (its own Kafka on :19092, Mailpit on :11025/:18025 and the two switches), make the throwaway
database, then run each drill. Keep the laptop awake (lid open, on power): a drill stops by itself if the computer sleeps.</p>
<pre><code>.venv/bin/python loadtest/lab.py up
.venv/bin/python loadtest/lab.py db --fresh
.venv/bin/python loadtest/env.py MODE=redis SWITCHED=1 .venv/bin/python loadtest/drills.py postgres   # rabbitmq, kafka, overflow, kill, mail, otp
.venv/bin/python loadtest/report4.py
.venv/bin/python loadtest/lab.py down</code></pre>
<p class="note">The tests share the snip_test vhost: don't run them during a drill. Made by loadtest/report4.py from
loadtest/results/; the written parts are loadtest/findings4.html.</p></div>
</main><script>{SCRIPT}</script></body></html>"""


if __name__ == "__main__":
    (HERE / "module4.html").write_text(build())
    print(f"wrote {HERE / 'module4.html'}")
