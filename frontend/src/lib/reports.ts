// Reports (Phase 21, PRD FR-RP1–RP7): the shapes the /reports API sends back (routes/admin/reports.py and
// services/admin/reports.py on the backend), and small helpers for the Reports page and the "Export CSV" buttons.
//   POST /reports (202, with an Idempotency-Key) · GET /reports · GET /reports/{id}/download
//   POST /reports/{id}/cancel · DELETE /reports/schedules/{id}
// A report is built in the background: the page asks again every 2 seconds while one is waiting or running.

import { api } from "./api";

export type ReportKind = "clicks" | "links" | "shared";
export type ReportFormat = "pdf" | "csv";
export type ReportStatus = "queued" | "running" | "ready" | "expired" | "failed" | "cancelled";

export type ListFilters = {
  view: "all" | "mine" | "owner_disabled" | "trash";
  q: string;
  tag: string | null;
  sort: "newest" | "oldest" | "title";
};

export type Report = {
  id: number;
  kind: ReportKind;
  title: string; // "Diwali Campaign 2026 · 1–18 Dec 2026"
  format: ReportFormat;
  workspace: { id: number; name: string | null } | null; // null: all of yours
  starts_on: string | null;
  ends_on: string | null;
  time_zone: string;
  filters: Partial<ListFilters>;
  status: ReportStatus;
  progress: number; // 0–100
  step: string | null; // "building charts"
  position: number | null; // queued: 1 = next
  attempts: number;
  max_attempts: number;
  error: string | null;
  email_me: boolean;
  scheduled: boolean; // made by "Repeat every Monday"
  created_at: string;
  finished_at: string | null;
  next_try_at: string | null; // waiting for a retry
  expires_at: string | null; // ready until then
  file_name: string | null;
  file_bytes: number | null;
  can_download: boolean;
  can_cancel: boolean;
};

export type Schedule = {
  id: number;
  title: string; // "Every Monday 08:00 · Diwali Campaign 2026 · PDF"
  workspace: { id: number; name: string | null } | null;
  format: ReportFormat;
  email_me: boolean;
  time_zone: string;
  next_run_at: string;
  last_run_at: string | null;
};

export type ReportList = {
  reports: Report[];
  schedules: Schedule[];
  waiting: number;
  max_waiting: number; // 5
  link_days: number; // 7
  keep_days: number;
  max_days: number; // 366
};

export type NewReport = {
  kind: ReportKind;
  format: ReportFormat;
  workspace_id: number | null;
  starts_on?: string | null;
  ends_on?: string | null;
  time_zone: string;
  email_me: boolean;
  repeat_weekly?: boolean;
  filters?: ListFilters;
};

/** Where the person is: their days are counted there ("Asia/Kolkata"). */
export function myTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

/** Asks for a report. key: the Idempotency-Key, the same for the same request sent again (FR-ID2). */
export function askForReport(body: NewReport, key: string): Promise<Report & { schedule: Schedule | null }> {
  return api<Report & { schedule: Schedule | null }>("/reports", { method: "POST", auth: true, body, headers: { "Idempotency-Key": key } });
}

/** The same report asked for again ("Try again"). */
export function sameRequest(report: Report): NewReport {
  return {
    kind: report.kind,
    format: report.format,
    workspace_id: report.workspace?.id ?? null,
    starts_on: report.starts_on,
    ends_on: report.ends_on,
    time_zone: report.time_zone,
    email_me: report.email_me,
    repeat_weekly: false,
    ...(report.kind === "links" ? { filters: { view: "all", q: "", tag: null, sort: "newest", ...report.filters } } : {}),
  };
}

// ---------- days ----------

/** "2026-12-22" for a date in the browser's time zone. */
export function isoDay(day: Date): string {
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
}

export type RangeChoice = "7d" | "30d" | "this_month" | "last_month" | "custom";
export const RANGE_CHOICES: { value: RangeChoice; label: string }[] = [
  { value: "7d", label: "Last 7 days" },
  { value: "30d", label: "Last 30 days" },
  { value: "this_month", label: "This month" },
  { value: "last_month", label: "Last month" },
  { value: "custom", label: "Pick the days…" },
];

/** The first and last day (both included) of a choice, ending today at the latest. */
export function daysOf(choice: Exclude<RangeChoice, "custom">, today: Date = new Date()): { starts_on: string; ends_on: string } {
  const y = today.getFullYear();
  const m = today.getMonth();
  const back = (days: number) => new Date(y, m, today.getDate() - days);
  switch (choice) {
    case "7d":
      return { starts_on: isoDay(back(6)), ends_on: isoDay(today) };
    case "30d":
      return { starts_on: isoDay(back(29)), ends_on: isoDay(today) };
    case "this_month":
      return { starts_on: isoDay(new Date(y, m, 1)), ends_on: isoDay(today) };
    case "last_month":
      return { starts_on: isoDay(new Date(y, m - 1, 1)), ends_on: isoDay(new Date(y, m, 0)) };
  }
}

const MONTH = new Intl.DateTimeFormat("en-GB", { month: "short" });

/** "1–18 Dec 2026" · "25 Nov – 3 Dec 2026", as the backend names reports. */
export function daysText(starts_on: string, ends_on: string): string {
  const [a, b] = [new Date(`${starts_on}T00:00:00`), new Date(`${ends_on}T00:00:00`)];
  const day = (d: Date) => `${d.getDate()} ${MONTH.format(d)}`;
  if (starts_on === ends_on) return `${day(a)} ${a.getFullYear()}`;
  if (a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth()) return `${a.getDate()}–${day(b)} ${b.getFullYear()}`;
  if (a.getFullYear() === b.getFullYear()) return `${day(a)} – ${day(b)} ${b.getFullYear()}`;
  return `${day(a)} ${a.getFullYear()} – ${day(b)} ${b.getFullYear()}`;
}

/** Days from one date to another, both included. */
export function dayCount(starts_on: string, ends_on: string): number {
  return Math.round((new Date(`${ends_on}T00:00:00Z`).getTime() - new Date(`${starts_on}T00:00:00Z`).getTime()) / 86_400_000) + 1;
}

// ---------- words for the list ----------

export function ordinal(n: number): string {
  const tens = n % 100;
  const suffix = tens >= 11 && tens <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" } as Record<number, string>)[n % 10] ?? "th";
  return `${n}${suffix}`;
}

/** "Just now", "5 min ago", "3 h ago", "Yesterday", "4 days ago". */
export function ago(iso: string, now: number = Date.now()): string {
  const minutes = Math.floor((now - new Date(iso).getTime()) / 60_000);
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)} h ago`;
  const days = Math.floor(minutes / (24 * 60));
  return days === 1 ? "Yesterday" : `${days} days ago`;
}

/** "expires in 3 days" · "expires in 5 h" · "expires soon". */
export function expiresIn(iso: string | null, now: number = Date.now()): string {
  if (!iso) return "";
  const hours = (new Date(iso).getTime() - now) / 3_600_000;
  if (hours >= 48) return `expires in ${Math.round(hours / 24)} days`; // just made: "7 days", not "6"
  if (hours >= 1) return `expires in ${Math.floor(hours)} h`;
  return "expires soon";
}

export function fileSize(bytes: number | null): string {
  if (!bytes) return "";
  return bytes >= 1_000_000 ? `${(bytes / 1_000_000).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1000))} KB`;
}

export const FORMAT_LABEL: Record<ReportFormat, string> = { pdf: "PDF — charts + tables", csv: "CSV — every click" };
