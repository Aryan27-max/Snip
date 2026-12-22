"use client";

// The admin's Audit log: who did what to what, and when, for this company. One row per event, written by the
// audit worker; nobody can change or delete a row, not even through the app (migration 0020).
//   GET /admin/audit?event=...&before=...

import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, Card, PageLoading } from "@/components/ui";

type Entry = {
  id: number;
  event: string;
  actor_id: number | null;
  actor: string | null;
  target: string | null;
  at: string;
  details: Record<string, unknown>;
};

type Log = { entries: Entry[]; events: string[]; total: number; next_before: number | null };

// Plain words for each event; an unknown one shows as it is.
const EVENT_NAMES: Record<string, string> = {
  "link.created": "Link created",
  "link.updated": "Link changed",
  "link.deleted": "Link moved to Trash",
  "link.restored": "Link restored",
  "link.shared": "Link shared",
  "link.unshared": "Share removed",
  "link.spike": "Link over its click limit",
  "share.expiring": "Share ends tomorrow (reminder)",
  "user.invited": "User invited",
  "user.invite_revoked": "Invite revoked",
  "user.disabled": "User disabled",
  "user.enabled": "User enabled",
  "user.role_changed": "Role changed",
  "invite.expiring": "Invite expires soon (reminder)",
  "password.reset_requested": "Password reset requested",
  "report.requested": "Report asked for",
  "report.ready": "Report ready",
  "report.failed": "Report failed",
  "report.cancelled": "Report cancelled",
  "system.warning": "System warning",
};

// The few details worth a glance in the table; the full payload is one click away.
function summary(e: Entry): string {
  const d = e.details;
  const parts = [
    typeof d.label === "string" ? d.label : null,
    typeof d.user_name === "string" ? d.user_name : null,
    typeof d.viewer_name === "string" ? `with ${d.viewer_name}` : null,
    Array.isArray(d.role) ? `${d.role[0]} → ${d.role[1]}` : null,
    d.detail && typeof d.detail === "object" && Object.keys(d.detail).length && e.event === "link.updated"
      ? `changed: ${Object.keys(d.detail).join(", ")}`
      : null,
    typeof d.how === "string" ? d.how.replaceAll("_", " ") : null,
  ];
  return parts.filter(Boolean).join(" · ");
}

export default function AuditLogPage() {
  const session = useSession({ adminOnly: true });
  const [filter, setFilter] = useState("");
  const [log, setLog] = useState<Log | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Log>(`/admin/audit${filter ? `?event=${encodeURIComponent(filter)}` : ""}`, { auth: true })
      .then(setLog)
      .catch((e: ApiError) => setError(e.message));
  }, [filter]);

  useEffect(() => {
    if (session) load();
  }, [session, load]);

  async function older() {
    if (!log?.next_before) return;
    setLoadingMore(true);
    try {
      const query = new URLSearchParams({ before: String(log.next_before), ...(filter ? { event: filter } : {}) });
      const more = await api<Log>(`/admin/audit?${query}`, { auth: true });
      setLog({ ...more, entries: [...log.entries, ...more.entries] });
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoadingMore(false);
    }
  }

  if (!session) return <PageLoading />;

  return (
    <AppShell session={session} variant="admin">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Audit log</h1>
          <p className="mt-1 text-sm text-muted">
            Everything that happened in your company, one row per event. Rows can&apos;t be changed or deleted.
            {log ? ` ${log.total.toLocaleString()} in all.` : ""}
          </p>
        </div>
        <div className="flex gap-2">
          <select
            aria-label="Show only"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            className="rounded-lg border border-line bg-white px-3 py-2 text-sm"
          >
            <option value="">Every event</option>
            <option value="link.">Links</option>
            <option value="user.">Users</option>
            <option value="report.">Reports</option>
            <option value="system.">System</option>
            {log?.events.map((name) => (
              <option key={name} value={name}>
                {EVENT_NAMES[name] ?? name}
              </option>
            ))}
          </select>
          <Button
            variant="secondary"
            onClick={() => {
              setError(null);
              load();
            }}
          >
            Refresh
          </Button>
        </div>
      </div>

      {error && (
        <div className="mt-4">
          <Alert>{error}</Alert>
        </div>
      )}

      <Card className="mt-5 overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="border-b border-line text-left text-xs font-semibold uppercase tracking-wide text-muted">
            <tr>
              <th className="px-5 py-3">When</th>
              <th className="px-5 py-3">Event</th>
              <th className="px-5 py-3">Who</th>
              <th className="px-5 py-3">What</th>
              <th className="px-5 py-3" />
            </tr>
          </thead>
          <tbody>
            {log === null && <Empty text="Loading…" />}
            {log !== null && log.entries.length === 0 && <Empty text="Nothing here yet." />}
            {log?.entries.map((e) => (
              <FragmentRow key={e.id} entry={e} open={open === e.id} onToggle={() => setOpen(open === e.id ? null : e.id)} />
            ))}
          </tbody>
        </table>
        {log?.next_before && (
          <div className="border-t border-line px-5 py-3 text-center">
            <Button variant="secondary" loading={loadingMore} onClick={older}>
              Show older
            </Button>
          </div>
        )}
      </Card>
    </AppShell>
  );
}

function FragmentRow({ entry, open, onToggle }: { entry: Entry; open: boolean; onToggle: () => void }) {
  return (
    <>
      <tr className="border-b border-line align-top last:border-0">
        <td className="whitespace-nowrap px-5 py-3 text-muted">{formatDate(entry.at)}</td>
        <td className="px-5 py-3 font-semibold text-ink">{EVENT_NAMES[entry.event] ?? entry.event}</td>
        <td className="px-5 py-3">
          {entry.actor ?? (entry.details.how === "forgot_password" ? "The Forgot password page" : "Snip (automatic)")}
        </td>
        <td className="px-5 py-3">
          <span className="font-mono text-xs text-muted">{entry.target ?? "—"}</span>
          <span className="block">{summary(entry)}</span>
        </td>
        <td className="px-5 py-3 text-right">
          <button onClick={onToggle} className="text-xs font-semibold text-brand underline" aria-expanded={open}>
            {open ? "Hide details" : "Details"}
          </button>
        </td>
      </tr>
      {open && (
        <tr className="border-b border-line bg-gray-50">
          <td colSpan={5} className="px-5 py-3">
            <pre className="overflow-x-auto whitespace-pre-wrap break-words font-mono text-xs text-ink">
              {JSON.stringify(entry.details, null, 2)}
            </pre>
          </td>
        </tr>
      )}
    </>
  );
}

function Empty({ text }: { text: string }) {
  return (
    <tr>
      <td colSpan={5} className="px-5 py-8 text-center text-muted">
        {text}
      </td>
    </tr>
  );
}
