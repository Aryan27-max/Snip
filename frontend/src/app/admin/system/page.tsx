"use client";

// System health (Phase 22; PRD FR-OPS1, FR-OPS2): every queue at a glance, for the admins of the company that
// runs Snip (OPS_COMPANY_DOMAIN; any other admin is sent back to Users). GET /admin/system-health, every 5 s
// while the tab is open. Counts only: what a message says is never read.
//
// Where the numbers come from (backend: services/admin/system_health.py): RabbitMQ's management API for its queues,
// Kafka for the clicks (the PRD's clicks.write runs on Kafka here), and the worker, which samples everything
// every 10 s and keeps the last hour for the chart. Warnings (FR-OPS2): a dead letter, or a queue that was
// deeper at every minute mark for 5 minutes; when one starts the admins also get a notice (and an email).
//
// The chart is one series (clicks waiting), so one colour (the brand indigo) and no legend: a 2px line with a
// light area under it, one dashed gridline at the top value, a crosshair and tooltip on hover or with the arrow
// keys, and "Show as table" for every reading without the chart. A gap in the line: the worker wasn't sampling.

import { CircleCheck, CircleMinus, CircleQuestionMark, CircleX, Clock, TriangleAlert } from "lucide-react";
import { useRouter } from "next/navigation";
import { type KeyboardEvent, type MouseEvent, useCallback, useEffect, useRef, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { Alert, Card, PageLoading } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { formatCount } from "@/lib/links";
import { useSession } from "@/lib/useSession";

type Tone = "ok" | "idle" | "waiting" | "warning" | "unknown";

type Row = {
  name: string;
  label: string;
  broker: "kafka" | "rabbitmq";
  ready: number | null;
  unacked: number | null;
  consumers: number | null;
  in: number | null;
  acked: number | null;
  retrying: number | null;
  dead_letters: number | null;
  state: { tone: Tone; text: string };
};

type AnyQueue = {
  name: string;
  role: "work" | "retry" | "wait" | "dead letters" | "other";
  ready: number;
  unacked: number;
  consumers: number;
  in: number;
  acked: number;
  state: string;
};

type Warning = {
  key: string;
  kind: "dead_letters" | "growing";
  queue: string;
  count: number;
  title: string;
  text: string;
  since: string;
};

type Point = [string, number]; // [when, clicks waiting]

type Health = {
  checked_at: string;
  fresh: boolean; // false: the worker isn't sampling, so these numbers were read just now and the chart is paused
  worker: "running" | "not running";
  rabbitmq: "active" | "not reachable";
  kafka: "active" | "not reachable";
  totals: { in: number; acked: number; consumers: number; dead_letters: number };
  warnings: Warning[];
  queues: Row[];
  all_queues: AnyQueue[];
  chart: { queue: string; points: Point[] };
  sample_seconds: number;
  history_minutes: number;
  growing_minutes: number;
};

const POLL_MS = 5000;

const TONES: Record<Tone, { icon: typeof CircleCheck; className: string }> = {
  ok: { icon: CircleCheck, className: "text-emerald-700" },
  idle: { icon: CircleMinus, className: "text-muted" },
  waiting: { icon: Clock, className: "text-amber-700" },
  warning: { icon: TriangleAlert, className: "text-red-700" },
  unknown: { icon: CircleQuestionMark, className: "text-muted" },
};

const ROLE_NAMES: Record<AnyQueue["role"], string> = {
  work: "Work",
  retry: "Retry",
  wait: "Waits on purpose",
  "dead letters": "Dead letters",
  other: "Other",
};

/** "—" for no number; "0.4" under 10 a second; "1,240" from 10 up. */
function rate(n: number | null): string {
  if (n === null) return "—";
  return n < 10 ? n.toFixed(1) : formatCount(Math.round(n));
}

const count = (n: number | null) => (n === null ? "—" : formatCount(n));

const clock = (iso: string, seconds = false) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}) });

export default function SystemHealthPage() {
  const session = useSession({ adminOnly: true });
  const router = useRouter();
  const allowed = session?.user.system_health === true;
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [asTable, setAsTable] = useState(false);
  const [everyQueue, setEveryQueue] = useState(false);

  useEffect(() => {
    if (session && !allowed) router.replace("/admin/users"); // an admin, but not of the company that runs Snip
  }, [session, allowed, router]);

  const load = useCallback(
    () =>
      api<Health>("/admin/system-health", { auth: true })
        .then((h) => {
          setHealth(h);
          setError(null);
        })
        .catch((e: ApiError) => setError(e.message)),
    [],
  );

  useEffect(() => {
    if (!allowed) return;
    load();
    const timer = setInterval(() => document.visibilityState === "visible" && load(), POLL_MS); // not in a hidden tab
    return () => clearInterval(timer);
  }, [allowed, load]);

  if (!session || !allowed) return <PageLoading />;

  return (
    <AppShell session={session} variant="admin">
      <h1 className="text-2xl font-bold">System health</h1>
      <p className="mt-1 text-sm text-muted">
        Every company&apos;s queues together. Counts only, never what a message says.
        {health && ` Read at ${clock(health.checked_at, true)}.`}
      </p>

      {error && (
        <div className="mt-4">
          <Alert>{error}</Alert>
        </div>
      )}
      {!health && !error && <p className="mt-6 text-sm text-muted">Loading…</p>}

      {health && (
        <>
          <div className="mt-4 flex flex-wrap gap-2">
            <Pill up={health.worker === "running"} label={`Worker ${health.worker}`} />
            <Pill up={health.rabbitmq === "active"} label={`RabbitMQ ${health.rabbitmq}`} />
            <Pill up={health.kafka === "active"} label={`Kafka ${health.kafka}`} />
          </div>

          {!health.fresh && (
            <div className="mt-4">
              <Alert tone="warning">
                The worker isn&apos;t sampling (is it running?), so the chart and the &ldquo;growing&rdquo; warning are
                paused. The numbers below were read just now.
              </Alert>
            </div>
          )}

          <Warnings list={health.warnings} minutes={health.growing_minutes} />

          <div className="mt-6 grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Tile label="Messages in / s" value={rate(health.totals.in)} />
            <Tile label="Acked / s" value={rate(health.totals.acked)} />
            <Tile label="Consumers online" value={formatCount(health.totals.consumers)} />
            <Tile label="Dead letters" value={formatCount(health.totals.dead_letters)} alarm={health.totals.dead_letters > 0} />
          </div>

          <Card className="mt-6 p-5">
            <div className="flex items-start justify-between gap-4">
              <div>
                <h2 className="font-semibold">Click queue</h2>
                <p className="mt-0.5 text-xs text-muted">
                  Clicks published but not saved to Postgres yet: the last {health.history_minutes} minutes, a reading
                  every {health.sample_seconds} s. (The PRD&apos;s clicks.write: here clicks run on Kafka.)
                </p>
              </div>
              <button
                type="button"
                onClick={() => setAsTable(!asTable)}
                className="shrink-0 text-sm font-semibold text-brand hover:underline"
              >
                {asTable ? "Show as chart" : "Show as table"}
              </button>
            </div>
            {asTable ? (
              <ReadingsTable points={health.chart.points} />
            ) : (
              <DepthChart points={health.chart.points} minutes={health.history_minutes} every={health.sample_seconds} />
            )}
          </Card>

          <div className="mt-8 flex items-baseline justify-between">
            <h2 className="font-semibold">Queues</h2>
            <button
              type="button"
              onClick={() => setEveryQueue(!everyQueue)}
              className="text-sm font-semibold text-brand hover:underline"
            >
              {everyQueue ? "Hide the other queues" : `Show every queue (${health.all_queues.length})`}
            </button>
          </div>
          <QueueTable rows={health.queues} />
          {everyQueue && <EveryQueueTable queues={health.all_queues} />}

          <p className="mt-4 text-xs text-muted">
            Ready: waiting for a worker. Unacked: a worker has it now. Retrying: waiting in the retry queues to be tried
            again. Dead letters: failed for good. A warning starts when a dead letter appears or a queue is deeper at
            every minute mark for {health.growing_minutes} minutes; this company&apos;s admins then get a notice.
          </p>
        </>
      )}
    </AppShell>
  );
}

function Pill({ up, label }: { up: boolean; label: string }) {
  const Icon = up ? CircleCheck : CircleX;
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold ${up ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-red-200 bg-red-50 text-red-800"}`}
    >
      <Icon size={14} aria-hidden /> {label}
    </span>
  );
}

function Warnings({ list, minutes }: { list: Warning[]; minutes: number }) {
  if (list.length === 0) {
    return (
      <p className="mt-4 flex items-center gap-1.5 text-sm text-emerald-800">
        <CircleCheck size={16} aria-hidden /> No warnings: no dead letters, and no queue has grown for {minutes} minutes.
      </p>
    );
  }
  return (
    <div className="mt-4 space-y-2">
      {list.map((w) => (
        <Alert key={w.key} tone="error">
          <p className="flex items-center gap-1.5 font-semibold">
            <TriangleAlert size={16} aria-hidden /> {w.title}
            <span className="font-normal text-red-700">· since {clock(w.since)}</span>
          </p>
          <p className="mt-1">{w.text}</p>
        </Alert>
      ))}
    </div>
  );
}

function Tile({ label, value, alarm = false }: { label: string; value: string; alarm?: boolean }) {
  return (
    <div className={`rounded-lg border bg-white px-4 py-3 ${alarm ? "border-red-200" : "border-line"}`}>
      <p className="flex items-center gap-1 text-xs text-muted">
        {alarm && <TriangleAlert size={12} className="text-red-700" aria-label="Warning" />}
        {label}
      </p>
      <p className={`mt-1 truncate text-2xl font-bold tabular-nums ${alarm ? "text-red-700" : ""}`}>{value}</p>
    </div>
  );
}

function State({ tone, text }: { tone: Tone; text: string }) {
  const { icon: Icon, className } = TONES[tone];
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap font-medium ${className}`}>
      <Icon size={14} aria-hidden /> {text}
    </span>
  );
}

function QueueTable({ rows }: { rows: Row[] }) {
  return (
    <Card className="mt-3 overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="border-b border-line text-left text-xs font-semibold uppercase tracking-wide text-muted">
          <tr>
            <th className="px-5 py-3">Queue</th>
            <th className="px-3 py-3 text-right">Ready</th>
            <th className="px-3 py-3 text-right">Unacked</th>
            <th className="px-3 py-3 text-right">Consumers</th>
            <th className="px-3 py-3 text-right">In&nbsp;/&nbsp;s</th>
            <th className="px-3 py-3 text-right">Acked&nbsp;/&nbsp;s</th>
            <th className="px-3 py-3 text-right">Retrying</th>
            <th className="px-3 py-3 text-right">Dead letters</th>
            <th className="px-5 py-3">State</th>
          </tr>
        </thead>
        <tbody className="tabular-nums">
          {rows.map((r) => (
            <tr key={r.name} className="border-t border-line first:border-t-0">
              <td className="px-5 py-3">
                <p className="font-medium">{r.label}</p>
                <p className="font-mono text-xs text-muted">
                  {r.name}
                  {r.broker === "kafka" && " · Kafka"}
                </p>
              </td>
              <td className="px-3 py-3 text-right">{count(r.ready)}</td>
              <td className="px-3 py-3 text-right">{count(r.unacked)}</td>
              <td className="px-3 py-3 text-right">{count(r.consumers)}</td>
              <td className="px-3 py-3 text-right">{rate(r.in)}</td>
              <td className="px-3 py-3 text-right">{rate(r.acked)}</td>
              <td className="px-3 py-3 text-right">{count(r.retrying)}</td>
              <td className={`px-3 py-3 text-right ${r.dead_letters ? "font-bold text-red-700" : ""}`}>{count(r.dead_letters)}</td>
              <td className="px-5 py-3">
                <State tone={r.state.tone} text={r.state.text} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function EveryQueueTable({ queues }: { queues: AnyQueue[] }) {
  return (
    <Card className="mt-3 max-h-[28rem] overflow-auto">
      <table className="w-full text-sm">
        <thead className="sticky top-0 border-b border-line bg-white text-left text-xs font-semibold uppercase tracking-wide text-muted">
          <tr>
            <th className="px-5 py-3">RabbitMQ queue</th>
            <th className="px-3 py-3">Kind</th>
            <th className="px-3 py-3 text-right">Ready</th>
            <th className="px-3 py-3 text-right">Unacked</th>
            <th className="px-3 py-3 text-right">Consumers</th>
            <th className="px-3 py-3 text-right">In&nbsp;/&nbsp;s</th>
            <th className="px-3 py-3 text-right">Acked&nbsp;/&nbsp;s</th>
            <th className="px-5 py-3">RabbitMQ state</th>
          </tr>
        </thead>
        <tbody className="tabular-nums">
          {queues.map((q) => (
            <tr key={q.name} className="border-t border-line first:border-t-0">
              <td className="px-5 py-2 font-mono text-xs">{q.name}</td>
              <td className="px-3 py-2 text-xs text-muted">{ROLE_NAMES[q.role]}</td>
              <td className={`px-3 py-2 text-right ${q.role === "dead letters" && q.ready + q.unacked > 0 ? "font-bold text-red-700" : ""}`}>
                {formatCount(q.ready)}
              </td>
              <td className="px-3 py-2 text-right">{formatCount(q.unacked)}</td>
              <td className="px-3 py-2 text-right">{formatCount(q.consumers)}</td>
              <td className="px-3 py-2 text-right">{rate(q.in)}</td>
              <td className="px-3 py-2 text-right">{rate(q.acked)}</td>
              <td className="px-5 py-2 text-xs text-muted">{q.state}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

/** The smallest 1, 2 or 5 × 10ⁿ at or above n: the chart's top line. */
function niceTop(n: number): number {
  if (n <= 0) return 1;
  const step = 10 ** Math.floor(Math.log10(n));
  return [1, 2, 5, 10].map((m) => m * step).find((v) => v >= n) ?? 10 * step;
}

function DepthChart({ points, minutes, every }: { points: Point[]; minutes: number; every: number }) {
  const plot = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  if (points.length < 2) {
    return (
      <p className="mt-4 rounded-lg border border-dashed border-line px-4 py-10 text-center text-sm text-muted">
        No readings yet: the worker takes one every {every} s while it runs.
      </p>
    );
  }

  const times = points.map(([at]) => Date.parse(at));
  const values = points.map(([, v]) => v);
  const end = times[times.length - 1];
  const start = end - minutes * 60_000;
  const max = Math.max(...values);
  const top = niceTop(max);
  const W = 1000; // the SVG's own units; it stretches to the card's width
  const H = 160;
  const x = (t: number) => ((t - start) / (end - start)) * W;
  const y = (v: number) => H - (v / top) * H;

  // The line breaks where readings are missing (more than 3 sampling times apart): the worker wasn't sampling.
  const runs: number[][] = [];
  times.forEach((t, i) => {
    if (t < start) return;
    if (i === 0 || t - times[i - 1] > 3 * every * 1000 || runs.length === 0) runs.push([i]);
    else runs[runs.length - 1].push(i);
  });
  const line = runs.map((run) => run.map((i, n) => `${n ? "L" : "M"}${x(times[i]).toFixed(1)},${y(values[i]).toFixed(1)}`).join(" ")).join(" ");
  const area = runs
    .filter((run) => run.length > 1)
    .map((run) => `M${x(times[run[0]]).toFixed(1)},${H} ${run.map((i) => `L${x(times[i]).toFixed(1)},${y(values[i]).toFixed(1)}`).join(" ")} L${x(times[run[run.length - 1]]).toFixed(1)},${H} Z`)
    .join(" ");

  function nearest(clientX: number) {
    const box = plot.current?.getBoundingClientRect();
    if (!box) return null;
    const at = start + ((clientX - box.left) / box.width) * (end - start);
    let best = 0;
    times.forEach((t, i) => {
      if (Math.abs(t - at) < Math.abs(times[best] - at)) best = i;
    });
    return best;
  }

  function onKey(e: KeyboardEvent) {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const from = hover ?? points.length - 1;
    setHover(Math.min(points.length - 1, Math.max(0, from + (e.key === "ArrowRight" ? 1 : -1))));
  }

  const shown = hover;
  const left = shown !== null ? (x(times[shown]) / W) * 100 : 0;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => start + f * (end - start));

  return (
    <div className="mt-4">
      <div className="flex">
        <div
          ref={plot}
          role="img"
          tabIndex={0}
          aria-label={`Click queue: ${formatCount(values[values.length - 1])} clicks waiting now; the most in the last ${minutes} minutes, ${formatCount(max)}. Use the arrow keys to read each reading.`}
          className="relative h-40 flex-1 border-b border-line outline-none focus-visible:ring-2 focus-visible:ring-brand"
          onMouseMove={(e: MouseEvent) => setHover(nearest(e.clientX))}
          onMouseLeave={() => setHover(null)}
          onKeyDown={onKey}
          onBlur={() => setHover(null)}
        >
          {max > 0 && <div className="pointer-events-none absolute inset-x-0 top-0 border-t border-dashed border-line" />}
          <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="absolute inset-0 h-full w-full overflow-visible" aria-hidden>
            <path d={area} className="fill-brand/10" />
            <path d={line} fill="none" className="stroke-brand" strokeWidth={2} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
          </svg>
          {shown !== null && (
            <>
              <div className="pointer-events-none absolute inset-y-0 w-px bg-slate-400" style={{ left: `${left}%` }} />
              <div
                className="pointer-events-none absolute h-2 w-2 -translate-x-1/2 -translate-y-1/2 rounded-full bg-brand ring-2 ring-white"
                style={{ left: `${left}%`, top: `${(y(values[shown]) / H) * 100}%` }}
              />
              <div
                role="status"
                className="pointer-events-none absolute -top-9 z-10 -translate-x-1/2 whitespace-nowrap rounded-md border border-line bg-white px-2 py-1 text-xs shadow-sm"
                style={{ left: `min(max(${left}%, 4.5rem), calc(100% - 4.5rem))` }}
              >
                <b>{formatCount(values[shown])}</b> <span className="text-muted">waiting · {clock(points[shown][0], true)}</span>
              </div>
            </>
          )}
        </div>
        <div className="relative w-12 shrink-0 text-[11px] text-muted">
          {max > 0 && <span className="absolute -top-2 left-1">{formatCount(top)}</span>}
          <span className="absolute -bottom-2 left-1">0</span>
        </div>
      </div>
      <div className="mt-1 flex justify-between pr-12 text-[11px] text-muted">
        {ticks.map((t, i) => (
          <span key={i}>{i === ticks.length - 1 ? "now" : clock(new Date(t).toISOString())}</span>
        ))}
      </div>
    </div>
  );
}

function ReadingsTable({ points }: { points: Point[] }) {
  if (points.length === 0) return <p className="mt-4 text-sm text-muted">No readings yet.</p>;
  return (
    <div className="mt-4 max-h-60 overflow-y-auto rounded-lg border border-line">
      <table className="w-full text-sm">
        <thead className="sticky top-0 bg-gray-50 text-left text-xs text-muted">
          <tr>
            <th className="px-3 py-2 font-semibold">Read at</th>
            <th className="px-3 py-2 text-right font-semibold">Clicks waiting</th>
          </tr>
        </thead>
        <tbody>
          {[...points].reverse().map(([at, v]) => (
            <tr key={at} className="border-t border-line">
              <td className="px-3 py-1.5">{clock(at, true)}</td>
              <td className="px-3 py-1.5 text-right tabular-nums">{formatCount(v)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
