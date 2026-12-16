"use client";

// A link's click stats (PRD FR-L6): clicks, unique visitors, top source, clicks per day, and the top
// sources, devices and countries. Days are the reader's own days (the browser's time zone is sent).
//   GET /links/{id}/stats?days=30&tz=Asia/Kolkata     · Export: GET /links/{id}/clicks.csv (same period)
// Link-preview bots (WhatsApp, Slack …) are never counted; the note under the chart says how many came.
//
// The chart is one series, so one colour (the brand indigo, checked for contrast on white) and no legend.
// Bars are at most 24px wide with 2px gaps, rounded only at the top. Every bar has a tooltip on hover and
// on keyboard focus, and "Show as table" gives every number without the chart.

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { fileUrl, formatCount, timeZone, type Stats } from "@/lib/links";
import { Alert, Card } from "./ui";

const PERIODS = [7, 30, 90] as const;

const regionNames = (() => {
  try {
    return new Intl.DisplayNames(["en"], { type: "region" });
  } catch {
    return null;
  }
})();
const countryName = (code: string) => (code === "Unknown" ? "Unknown" : (regionNames?.of(code) ?? code));
const SOURCE_NAMES: Record<string, string> = {
  direct: "Direct", instagram: "Instagram", facebook: "Facebook", whatsapp: "WhatsApp", x: "X (Twitter)", linkedin: "LinkedIn",
  youtube: "YouTube", google: "Google", telegram: "Telegram", reddit: "Reddit", pinterest: "Pinterest", snapchat: "Snapchat", line: "LINE",
};
const sourceName = (name: string) => SOURCE_NAMES[name] ?? name;
const dayLabel = (day: string, long = false) =>
  new Date(`${day}T00:00:00`).toLocaleDateString("en-IN", long ? { weekday: "short", day: "numeric", month: "short" } : { day: "numeric", month: "short" });

export function LinkStats({ linkId, code }: { linkId: number; code: string }) {
  const [days, setDays] = useState<(typeof PERIODS)[number]>(30);
  const [stats, setStats] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [asTable, setAsTable] = useState(false);
  const tz = timeZone();

  useEffect(() => {
    api<Stats>(`/links/${linkId}/stats?days=${days}&tz=${encodeURIComponent(tz)}`, { auth: true })
      .then((s) => {
        setStats(s);
        setError(null);
      })
      .catch((e: ApiError) => setError(e.message));
  }, [linkId, days, tz]);

  return (
    <Card className="p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">Clicks</h2>
        <div className="flex items-center gap-2">
          <div role="group" aria-label="Period" className="flex rounded-lg border border-line p-0.5">
            {PERIODS.map((p) => (
              <button
                key={p}
                type="button"
                aria-pressed={days === p}
                onClick={() => setDays(p)}
                className={`rounded-md px-2.5 py-1 text-xs font-semibold ${days === p ? "bg-brand text-white" : "text-muted hover:bg-gray-50"}`}
              >
                {p} days
              </button>
            ))}
          </div>
          <a
            href={fileUrl(`/links/${linkId}/clicks.csv`, { days, tz })}
            download={`snip-${code}-clicks-${days}d.csv`}
            className="rounded-lg border border-line bg-white px-3 py-1.5 text-xs font-semibold hover:bg-gray-50"
          >
            Export CSV
          </a>
        </div>
      </div>

      {error && (
        <div className="mt-4">
          <Alert>{error}</Alert>
        </div>
      )}
      {!stats && !error && <p className="mt-4 text-sm text-muted">Loading…</p>}

      {stats && (
        <>
          <div className="mt-4 grid grid-cols-3 gap-3">
            <Tile label={`Clicks · ${stats.days} days`} value={formatCount(stats.clicks)} />
            <Tile label="Unique visitors" value={formatCount(stats.unique_visitors)} />
            <Tile label="Top source" value={stats.top_source ? sourceName(stats.top_source) : "—"} />
          </div>

          <div className="mt-6 flex items-center justify-between">
            <p className="text-sm font-semibold">Clicks per day</p>
            <button type="button" onClick={() => setAsTable(!asTable)} className="text-xs font-semibold text-brand hover:underline">
              {asTable ? "Show as chart" : "Show as table"}
            </button>
          </div>
          {asTable ? <DayTable perDay={stats.per_day} /> : <DayChart perDay={stats.per_day} />}
          <p className="mt-2 text-xs text-muted">
            Days in your time zone ({stats.time_zone}).
            {stats.bots > 0 && ` ${formatCount(stats.bots)} link-preview ${stats.bots === 1 ? "visit" : "visits"} (WhatsApp, Slack …) not counted.`}
          </p>

          <div className="mt-6 grid grid-cols-3 gap-6">
            <TopList title="Sources" rows={stats.sources} name={sourceName} />
            <TopList title="Devices" rows={stats.devices} name={(n) => n} />
            <TopList title="Countries" rows={stats.countries} name={countryName} />
          </div>
        </>
      )}
    </Card>
  );
}

function Tile({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-line px-4 py-3">
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-1 truncate text-2xl font-bold">{value}</p>
    </div>
  );
}

function DayChart({ perDay }: { perDay: Stats["per_day"] }) {
  const [hover, setHover] = useState<number | null>(null);
  const max = Math.max(...perDay.map((d) => d.clicks), 0);
  const top = max === 0 ? 1 : max;
  const shown = hover !== null ? perDay[hover] : null;
  const ticks = [0, Math.floor((perDay.length - 1) / 2), perDay.length - 1];

  return (
    <div className="mt-3">
      <div className="relative h-40 border-b border-line" onMouseLeave={() => setHover(null)}>
        {/* one recessive gridline at the highest day, with its number */}
        {max > 0 && (
          <div className="pointer-events-none absolute inset-x-0 top-0 border-t border-dashed border-line">
            <span className="absolute -top-2 right-0 bg-white pl-1 text-[11px] text-muted">{formatCount(max)}</span>
          </div>
        )}
        <div className="absolute inset-0 flex items-end gap-[2px] pr-8">
          {perDay.map((d, i) => (
            <button
              key={d.day}
              type="button"
              aria-label={`${dayLabel(d.day, true)}: ${formatCount(d.clicks)} clicks`}
              onMouseEnter={() => setHover(i)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
              className="flex h-full min-w-0 flex-1 items-end justify-center outline-none focus-visible:bg-brand-soft"
            >
              <span
                className={`block w-full max-w-6 rounded-t ${hover === i ? "bg-brand-dark" : "bg-brand"}`}
                style={{ height: d.clicks ? `max(2px, ${(d.clicks / top) * 100}%)` : 0 }}
              />
            </button>
          ))}
        </div>
        {shown && (
          <div
            role="status"
            className="pointer-events-none absolute -top-9 z-10 -translate-x-1/2 whitespace-nowrap rounded-md border border-line bg-white px-2 py-1 text-xs shadow-sm"
            style={{ left: `calc(${((hover! + 0.5) / perDay.length) * 100}% - ${((hover! + 0.5) / perDay.length) * 32}px)` }}
          >
            <b>{formatCount(shown.clicks)}</b> <span className="text-muted">clicks · {dayLabel(shown.day, true)}</span>
          </div>
        )}
      </div>
      <div className="mt-1 flex justify-between pr-8 text-[11px] text-muted">
        {ticks.map((i, n) => (
          <span key={n}>{dayLabel(perDay[i].day)}</span>
        ))}
      </div>
    </div>
  );
}

function DayTable({ perDay }: { perDay: Stats["per_day"] }) {
  return (
    <div className="mt-3 max-h-60 overflow-y-auto rounded-lg border border-line">
      <table className="w-full text-sm">
        <thead className="sticky top-0 bg-gray-50 text-left text-xs text-muted">
          <tr>
            <th className="px-3 py-2 font-semibold">Day</th>
            <th className="px-3 py-2 text-right font-semibold">Clicks</th>
          </tr>
        </thead>
        <tbody>
          {[...perDay].reverse().map((d) => (
            <tr key={d.day} className="border-t border-line">
              <td className="px-3 py-1.5">{dayLabel(d.day, true)}</td>
              <td className="px-3 py-1.5 text-right tabular-nums">{formatCount(d.clicks)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function TopList({ title, rows, name }: { title: string; rows: Stats["sources"]; name: (n: string) => string }) {
  const max = Math.max(...rows.map((r) => r.clicks), 1);
  return (
    <div>
      <p className="text-xs font-semibold uppercase tracking-wide text-muted">{title}</p>
      {rows.length === 0 ? (
        <p className="mt-2 text-sm text-muted">No clicks yet.</p>
      ) : (
        <ul className="mt-2 space-y-2">
          {rows.map((r) => (
            <li key={r.name} className="text-sm">
              <div className="flex justify-between gap-2">
                <span className="truncate">{name(r.name)}</span>
                <span className="tabular-nums text-muted">{formatCount(r.clicks)}</span>
              </div>
              <div className="mt-1 h-1.5 rounded-full bg-gray-100">
                <div className="h-1.5 rounded-full bg-brand" style={{ width: `${(r.clicks / max) * 100}%` }} />
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
