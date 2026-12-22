"use client";

// Reports (PRD FR-RP1–RP7, screen Q5): click analytics as PDF or CSV, built in the background, so you can leave
// this page. "Generate report" queues it at once (POST /reports answers 202). The list below shows each report's
// progress, and the page asks again every 2 seconds while one is waiting or being built.
//   GET /reports · POST /reports (Idempotency-Key) · POST /reports/{id}/cancel · GET /reports/{id}/download
//   DELETE /reports/schedules/{id}
// Each person sees only their own reports, and a report holds only what they can see (FR-RP5). Admins run the
// company, not its links: they make no reports (this page sends them home).

import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { fileUrl } from "@/lib/links";
import type { Prefs } from "@/lib/notifications";
import { rolesFor } from "@/lib/permissions";
import {
  ago,
  askForReport,
  dayCount,
  daysOf,
  daysText,
  expiresIn,
  fileSize,
  FORMAT_LABEL,
  isoDay,
  myTimeZone,
  type NewReport,
  ordinal,
  RANGE_CHOICES,
  type RangeChoice,
  type Report,
  type ReportFormat,
  type ReportList,
  type ReportStatus,
  sameRequest,
  type Schedule,
} from "@/lib/reports";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import type { WorkspaceSummary } from "@/lib/workspaces";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, Card, PageLoading } from "@/components/ui";

const POLL_MS = 2000;
const SELECT = "w-full rounded-lg border border-line bg-white px-3 py-2.5 text-sm outline-none focus:border-brand";

export default function ReportsPage() {
  const session = useSession({ roles: rolesFor("make_reports") });
  const [list, setList] = useState<ReportList | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null); // "new", or "cancel:7", "again:7", "stop:2"
  const [notice, setNotice] = useState<string | null>(null); // "“…” was added to the list below."
  const [emailDefault, setEmailDefault] = useState(true); // your notification setting for "a report is ready"
  // The Idempotency-Key for the request being sent: sent again (a lost answer, a second click), it keeps its key
  // and the server returns the report it already queued; a changed request, or a new one after a success, gets a new key.
  const attempt = useRef<{ body: string; key: string } | null>(null);

  const load = useCallback(
    () =>
      api<ReportList>("/reports", { auth: true })
        .then(setList)
        .catch((e: ApiError) => setError(e.message)),
    [],
  );

  useEffect(() => {
    if (!session) return;
    load();
    api<{ workspaces: WorkspaceSummary[] }>("/workspaces", { auth: true })
      .then((d) => setWorkspaces(d.workspaces.filter((w) => !w.archived_at)))
      .catch(() => undefined); // no list: "All my workspaces" still works
    api<Prefs>("/notifications/prefs", { auth: true })
      .then((p) => setEmailDefault(p.prefs.find((x) => x.event_type === "report.ready")?.email ?? true))
      .catch(() => undefined);
  }, [session, load]);

  // While anything is waiting or being built, ask again every 2 seconds.
  const active = list?.reports.some((r) => r.status === "queued" || r.status === "running") ?? false;
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [active, load]);

  /** Asks for a report; true if it was queued. */
  async function send(body: NewReport, what: string): Promise<boolean> {
    setBusy(what);
    setError(null);
    setNotice(null);
    const sent = JSON.stringify(body);
    if (attempt.current?.body !== sent) attempt.current = { body: sent, key: crypto.randomUUID() };
    try {
      const report = await askForReport(body, attempt.current.key);
      attempt.current = null; // done: the next report gets a new key
      // The list shows where it is now (2nd in line, running …): this line only says it was asked for.
      setNotice(`“${report.title}” was added to the list below.${report.schedule ? " It will also be made every Monday at 08:00." : ""}`);
      await load();
      return true;
    } catch (e) {
      setError((e as ApiError).message);
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function act(what: string, call: () => Promise<unknown>) {
    setBusy(what);
    setError(null);
    setNotice(null);
    try {
      await call();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      await load();
      setBusy(null);
    }
  }

  const cancel = (r: Report) => act(`cancel:${r.id}`, () => api(`/reports/${r.id}/cancel`, { method: "POST", auth: true }));
  const stop = (s: Schedule) => act(`stop:${s.id}`, () => api(`/reports/schedules/${s.id}`, { method: "DELETE", auth: true }));

  if (!session) return <PageLoading />;
  return (
    <AppShell session={session} variant="member">
      <h1 className="text-3xl font-bold">Reports</h1>
      <p className="mt-1 text-sm text-muted">Click analytics as PDF or CSV. Reports are built in the background — you can leave this page.</p>
      <div className="mt-5">
        <Alert tone="info">
          You&apos;ll get a notification when a report is ready, and an email if you tick &quot;Email me&quot;. Download links last {list?.link_days ?? 7} days.
        </Alert>
      </div>
      {error && (
        <div className="mt-4">
          <Alert>{error}</Alert>
        </div>
      )}

      <NewReportForm list={list} workspaces={workspaces} emailDefault={emailDefault} busy={busy} notice={notice} onSend={(body) => send(body, "new")} />

      <Card className="mt-6 overflow-x-auto">
        <h2 className="px-5 pt-5 font-semibold">Recent reports</h2>
        <table className="mt-3 w-full min-w-[760px] text-sm">
          <thead className="border-y border-line text-left text-xs font-semibold uppercase tracking-wide text-muted">
            <tr>
              <th className="w-2/5 px-5 py-2.5">Report</th>
              <th className="px-5 py-2.5">Status</th>
              <th className="px-5 py-2.5">Requested</th>
              <th className="px-5 py-2.5">
                <span className="sr-only">What you can do</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {list === null && (
              <tr>
                <td colSpan={4} className="px-5 py-8 text-center text-muted">
                  Loading…
                </td>
              </tr>
            )}
            {list?.reports.length === 0 && (
              <tr>
                <td colSpan={4} className="px-5 py-8 text-center text-muted">
                  No reports yet. Ask for one above: it shows here while it&apos;s being built.
                </td>
              </tr>
            )}
            {list?.reports.map((r) => (
              <ReportRow key={r.id} report={r} busy={busy} onCancel={() => cancel(r)} onAgain={() => send(sameRequest(r), `again:${r.id}`)} />
            ))}
          </tbody>
        </table>
      </Card>

      {list && list.schedules.length > 0 && (
        <Card className="mt-6 p-5">
          <h2 className="font-semibold">Repeating reports</h2>
          <ul className="mt-2 divide-y divide-line">
            {list.schedules.map((s) => (
              <li key={s.id} className="flex items-center justify-between gap-4 py-3 text-sm">
                <span>
                  <span className="block font-medium">{s.title}</span>
                  <span className="block text-xs text-muted">
                    Next: {formatDate(s.next_run_at)} · {s.email_me ? "with an email" : "in-app notice only"}
                  </span>
                </span>
                <Button variant="secondary" className="!px-3 !py-1.5" loading={busy === `stop:${s.id}`} disabled={busy !== null} onClick={() => stop(s)}>
                  Stop
                </Button>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </AppShell>
  );
}

/** "New report": the form. Its days start from today's date, so it's only drawn in the browser. */
function NewReportForm({ list, workspaces, emailDefault, busy, notice, onSend }: {
  list: ReportList | null;
  workspaces: WorkspaceSummary[];
  emailDefault: boolean;
  busy: string | null;
  notice: string | null;
  onSend: (body: NewReport) => Promise<boolean>;
}) {
  const [workspaceId, setWorkspaceId] = useState<number | null>(null); // null: all of mine
  const [range, setRange] = useState<RangeChoice>("30d");
  const [custom, setCustom] = useState(() => daysOf("30d"));
  const [format, setFormat] = useState<ReportFormat>("pdf");
  const [emailChoice, setEmailChoice] = useState<boolean | null>(null); // null: your notification setting
  const [weekly, setWeekly] = useState(false);

  const days = range === "custom" ? custom : daysOf(range);
  const today = isoDay(new Date());
  const maxDays = list?.max_days ?? 366;
  const problem =
    !days.starts_on || !days.ends_on
      ? "Pick the first and the last day."
      : days.starts_on > days.ends_on
        ? "The first day is after the last day."
        : days.ends_on > today
          ? "The last day can't be after today."
          : dayCount(days.starts_on, days.ends_on) > maxDays
            ? `One report covers at most ${maxDays} days.`
            : list && list.waiting >= list.max_waiting
              ? `You have ${list.max_waiting} reports waiting. Wait for one to finish, or cancel one.`
              : null;
  const email = emailChoice ?? emailDefault;

  async function generate(event: FormEvent) {
    event.preventDefault();
    const body: NewReport = { kind: "clicks", format, workspace_id: workspaceId, ...days, time_zone: myTimeZone(), email_me: email, repeat_weekly: weekly };
    if (await onSend(body)) setWeekly(false);
  }

  return (
    <Card className="mt-5 p-5">
        <form onSubmit={generate}>
          <h2 className="font-semibold">New report</h2>
          <div className="mt-3 grid gap-4 md:grid-cols-3">
            <label className="block text-sm">
              <span className="mb-1.5 block font-semibold">Workspace</span>
              <select value={workspaceId ?? ""} onChange={(e) => setWorkspaceId(e.target.value ? Number(e.target.value) : null)} className={SELECT}>
                <option value="">All my workspaces</option>
                {workspaces.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              <span className="mb-1.5 block font-semibold">Date range</span>
              <select value={range} onChange={(e) => setRange(e.target.value as RangeChoice)} className={SELECT}>
                {RANGE_CHOICES.map((c) => (
                  <option key={c.value} value={c.value}>
                    {c.value === "custom" ? c.label : `${c.label} · ${daysText(daysOf(c.value).starts_on, daysOf(c.value).ends_on)}`}
                  </option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              <span className="mb-1.5 block font-semibold">Format</span>
              <select value={format} onChange={(e) => setFormat(e.target.value as ReportFormat)} className={SELECT}>
                {(Object.keys(FORMAT_LABEL) as ReportFormat[]).map((f) => (
                  <option key={f} value={f}>
                    {FORMAT_LABEL[f]}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {range === "custom" && (
            <div className="mt-3 flex flex-wrap items-end gap-3 text-sm">
              <label className="block">
                <span className="mb-1.5 block font-semibold">First day</span>
                <input type="date" value={custom.starts_on} max={today} onChange={(e) => setCustom({ ...custom, starts_on: e.target.value })} className={SELECT} />
              </label>
              <label className="block">
                <span className="mb-1.5 block font-semibold">Last day</span>
                <input type="date" value={custom.ends_on} max={today} onChange={(e) => setCustom({ ...custom, ends_on: e.target.value })} className={SELECT} />
              </label>
            </div>
          )}

          <div className="mt-4 flex flex-wrap items-center gap-x-10 gap-y-3 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={email} onChange={(e) => setEmailChoice(e.target.checked)} className="h-4 w-4 accent-brand" />
              Email me when it&apos;s ready
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={weekly} onChange={(e) => setWeekly(e.target.checked)} className="h-4 w-4 accent-brand" />
              Repeat every Monday 08:00
            </label>
            <Button type="submit" className="ml-auto" loading={busy === "new"} disabled={busy !== null || problem !== null}>
              Generate report
            </Button>
          </div>
          <p className="mt-2 text-xs text-muted">
            {problem ??
              (weekly
                ? `Every Monday at 08:00 (${myTimeZone()}) you'll also get the week before, Monday to Sunday.`
                : `Days are counted in your time zone, ${myTimeZone()}. Link previews by bots aren't counted.`)}
          </p>
          {notice && (
            <p role="status" className="mt-2 text-sm font-medium text-emerald-700">
              {notice}
            </p>
          )}
        </form>
      </Card>
  );
}

const BADGE: Record<ReportStatus, string> = {
  running: "border-indigo-200 bg-brand-soft text-brand",
  queued: "border-amber-200 bg-amber-50 text-amber-800",
  ready: "border-emerald-200 bg-emerald-50 text-emerald-700",
  failed: "border-red-200 bg-red-50 text-red-700",
  cancelled: "border-line bg-gray-100 text-muted",
  expired: "border-line bg-gray-100 text-muted",
};

function statusLabel(r: Report): string {
  switch (r.status) {
    case "queued":
      if (r.attempts > 0) return `Trying again · try ${r.attempts + 1} of ${r.max_attempts}`;
      return r.position ? `Queued · ${ordinal(r.position)} in line` : "Queued";
    case "running":
      return r.attempts > 1 ? `Running · try ${r.attempts} of ${r.max_attempts}` : "Running";
    case "ready":
      return "Ready";
    case "failed":
      return `Failed · tried ${r.attempts}×`;
    case "cancelled":
      return "Cancelled";
    case "expired":
      return "Expired";
  }
}

function ReportRow({ report: r, busy, onCancel, onAgain }: { report: Report; busy: string | null; onCancel: () => void; onAgain: () => void }) {
  const what =
    r.kind === "clicks" ? (r.workspace ? (r.workspace.name ?? "a workspace you're no longer in") : "all workspaces") : r.kind === "links" ? "Links list" : "Shared with me";
  return (
    <tr className="border-b border-line align-top last:border-0">
      <td className="px-5 py-3">
        <span className="block font-semibold">{r.title}</span>
        <span className="block text-xs text-muted">{[r.format.toUpperCase(), what, r.scheduled ? "scheduled" : null].filter(Boolean).join(" · ")}</span>
      </td>
      <td className="px-5 py-3">
        <span className={`inline-block rounded-full border px-2 py-0.5 text-xs font-semibold ${BADGE[r.status]}`}>{statusLabel(r)}</span>
        {r.status === "running" && (
          <div className="mt-2 w-44">
            <div className="h-1.5 rounded-full bg-gray-200" role="progressbar" aria-label={`${r.title}: built so far`} aria-valuenow={r.progress} aria-valuemin={0} aria-valuemax={100}>
              <div className="h-1.5 rounded-full bg-brand transition-all" style={{ width: `${r.progress}%` }} />
            </div>
            <span className="mt-1 block text-xs text-muted">
              {r.progress}%{r.step ? ` · ${r.step}` : ""}
            </span>
          </div>
        )}
        {r.error && (r.status === "failed" || r.status === "queued") && (
          <span className="mt-1 block max-w-xs text-xs text-red-700">
            {r.error}
            {r.status === "queued" && r.next_try_at ? ` Next try at ${new Date(r.next_try_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}.` : ""}
          </span>
        )}
      </td>
      <td className="px-5 py-3 text-muted" title={new Date(r.created_at).toLocaleString()}>
        {ago(r.created_at)}
      </td>
      <td className="whitespace-nowrap px-5 py-3 text-right">
        {r.can_cancel && (
          <Button variant="secondary" className="!px-3 !py-1.5" loading={busy === `cancel:${r.id}`} disabled={busy !== null} onClick={onCancel}>
            Cancel
          </Button>
        )}
        {r.can_download && (
          <>
            <a href={fileUrl(`/reports/${r.id}/download`)} download className="inline-flex rounded-lg bg-brand px-3 py-1.5 text-sm font-semibold text-white hover:bg-brand-dark">
              Download
            </a>
            <span className="mt-1 block text-xs text-muted">
              {[fileSize(r.file_bytes), expiresIn(r.expires_at)].filter(Boolean).join(" · ")}
            </span>
          </>
        )}
        {(r.status === "failed" || r.status === "expired" || r.status === "cancelled") && (
          <Button variant="secondary" className="!px-3 !py-1.5" loading={busy === `again:${r.id}`} disabled={busy !== null} onClick={onAgain}>
            {r.status === "failed" ? "Try again" : "Make it again"}
          </Button>
        )}
      </td>
    </tr>
  );
}
