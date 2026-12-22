"use client";

// The admin's Email log (PRD FR-EM4): every email the worker tried to send for this company.
// GET /admin/emails, POST /admin/emails/{id}/retry, POST /admin/emails/retry-failed.
// Subjects and bodies are never shown: they hold sign-in codes and one-time links.

import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, Card, PageLoading } from "@/components/ui";

type Status = "queued" | "sent" | "retrying" | "failed";

type Email = {
  id: number;
  template: string;
  recipient: string;
  priority: number;
  status: Status;
  attempts: number;
  max_attempts: number;
  last_response: string | null;
  next_try_at: string | null;
  created_at: string | null;
  sent_at: string | null;
  can_retry: boolean;
};

type Log = { emails: Email[]; counts: Record<Status, number>; next_before: number | null };

const TEMPLATE_NAMES: Record<string, string> = {
  otp: "Sign-in code",
  reset: "Password reset link",
  invite: "Invite",
  welcome: "Welcome",
  password_changed: "Password changed",
  digest: "Clicks digest",
};

const STATUS_STYLE: Record<Status, string> = {
  sent: "bg-emerald-50 text-emerald-700",
  queued: "bg-slate-100 text-slate-700",
  retrying: "bg-amber-50 text-amber-800",
  failed: "bg-red-50 text-red-700",
};

const FILTERS: { value: Status | ""; label: string }[] = [
  { value: "", label: "All" },
  { value: "failed", label: "Failed" },
  { value: "retrying", label: "Retrying" },
  { value: "queued", label: "Queued" },
  { value: "sent", label: "Sent" },
];

export default function EmailLogPage() {
  const session = useSession({ adminOnly: true });
  const [filter, setFilter] = useState<Status | "">("");
  const [log, setLog] = useState<Log | null>(null);
  const [busy, setBusy] = useState<number | "all" | null>(null);
  const [notice, setNotice] = useState<{ tone: "error" | "success" | "info"; text: string } | null>(null);

  const load = useCallback(() => {
    api<Log>(`/admin/emails${filter ? `?status=${filter}` : ""}`, { auth: true })
      .then(setLog)
      .catch((e: ApiError) => setNotice({ tone: "error", text: e.message }));
  }, [filter]);

  useEffect(() => {
    if (session) load();
  }, [session, load]);

  async function retry(email: Email | null) {
    setBusy(email ? email.id : "all");
    setNotice(null);
    try {
      if (email) {
        await api(`/admin/emails/${email.id}/retry`, { method: "POST", auth: true });
        setNotice({ tone: "success", text: `The email to ${email.recipient} is queued again.` });
      } else {
        const r = await api<{ retried: number; missing: number }>("/admin/emails/retry-failed", { method: "POST", auth: true });
        const gone = r.missing ? ` ${r.missing} couldn't be retried: they're no longer in the dead-letter queue.` : "";
        setNotice({ tone: r.retried ? "success" : "info", text: `${r.retried} failed email(s) queued again.${gone}` });
      }
      load();
    } catch (e) {
      setNotice({ tone: "error", text: (e as ApiError).message });
      load();
    } finally {
      setBusy(null);
    }
  }

  if (!session) return <PageLoading />;
  const failed = log?.counts.failed ?? 0;

  return (
    <AppShell session={session} variant="admin">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Email log</h1>
          <p className="mt-1 text-sm text-muted">
            Every email Snip tried to send for your company. Failed sends are tried again after 10 seconds, 1 minute and 10 minutes.
          </p>
        </div>
        <div className="flex gap-2">
          <Button variant="secondary" onClick={load}>
            Refresh
          </Button>
          <Button disabled={failed === 0 || busy !== null} loading={busy === "all"} onClick={() => retry(null)}>
            Retry all failed{failed ? ` (${failed})` : ""}
          </Button>
        </div>
      </div>

      <div className="mt-5 flex flex-wrap gap-2" role="tablist" aria-label="Filter by status">
        {FILTERS.map((f) => (
          <button
            key={f.value || "all"}
            role="tab"
            aria-selected={filter === f.value}
            onClick={() => setFilter(f.value)}
            className={`rounded-full border px-3 py-1 text-xs font-semibold ${
              filter === f.value ? "border-brand bg-brand text-white" : "border-line bg-white text-ink"
            }`}
          >
            {f.label}
            {f.value && log ? ` · ${log.counts[f.value]}` : ""}
          </button>
        ))}
      </div>

      {notice && (
        <div className="mt-4">
          <Alert tone={notice.tone}>{notice.text}</Alert>
        </div>
      )}

      <Card className="mt-4 overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="border-b border-line text-left text-xs font-semibold uppercase tracking-wide text-muted">
            <tr>
              <th className="px-5 py-3">Email</th>
              <th className="px-5 py-3">Status</th>
              <th className="px-5 py-3">Attempt</th>
              <th className="px-5 py-3">Mail server&apos;s last answer</th>
              <th className="px-5 py-3">Next try</th>
              <th className="px-5 py-3" />
            </tr>
          </thead>
          <tbody>
            {log === null && <EmptyRow text="Loading…" />}
            {log !== null && log.emails.length === 0 && <EmptyRow text="No emails here yet." />}
            {log?.emails.map((email) => (
              <tr key={email.id} className="border-b border-line last:border-0 align-top">
                <td className="px-5 py-3.5">
                  <p className="font-semibold text-ink">{TEMPLATE_NAMES[email.template] ?? email.template}</p>
                  <p className="text-xs text-muted">{email.recipient}</p>
                  <p className="text-xs text-muted">
                    {formatDate(email.created_at)}
                    {email.priority >= 9 ? " · urgent" : ""}
                  </p>
                </td>
                <td className="px-5 py-3.5">
                  <span className={`rounded-full px-2 py-0.5 text-xs font-semibold capitalize ${STATUS_STYLE[email.status]}`}>
                    {email.status}
                  </span>
                  {email.sent_at && <p className="mt-1 text-xs text-muted">{formatDate(email.sent_at)}</p>}
                </td>
                <td className="px-5 py-3.5 tabular-nums">
                  {email.attempts}/{email.max_attempts}
                </td>
                <td className="max-w-xs px-5 py-3.5 font-mono text-xs text-muted break-words">{email.last_response ?? "—"}</td>
                <td className="px-5 py-3.5 text-muted">{email.status === "retrying" ? formatDate(email.next_try_at) : "—"}</td>
                <td className="px-5 py-3.5 text-right">
                  {email.can_retry && (
                    <Button
                      variant="secondary"
                      className="!py-1.5 whitespace-nowrap"
                      disabled={busy !== null}
                      loading={busy === email.id}
                      onClick={() => retry(email)}
                    >
                      Retry now
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </AppShell>
  );
}

function EmptyRow({ text }: { text: string }) {
  return (
    <tr>
      <td colSpan={6} className="px-5 py-8 text-center text-muted">
        {text}
      </td>
    </tr>
  );
}
