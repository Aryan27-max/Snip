"use client";

// Notifications (PRD FR-N1, FR-N2): what happened that concerns you, newest first, and how you want to hear about
// each kind: in the app, by email, both or neither. Sign-in codes and password resets are always emailed.
//   GET /notifications · POST /notifications/read-all · POST /notifications/{id}/read
//   GET /notifications/prefs · PUT /notifications/prefs
// The list loads when the page opens; nothing arrives live (FR-N5). "Refresh" asks again.

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { announceUnread, type Feed, type Notice, type Pref, type Prefs } from "@/lib/notifications";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, Card, PageLoading } from "@/components/ui";

export default function NotificationsPage() {
  const session = useSession();
  const router = useRouter();
  const [feed, setFeed] = useState<Feed | null>(null);
  const [prefs, setPrefs] = useState<Prefs | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null); // "all", "older", or the event_type being saved

  const load = useCallback(() => {
    api<Feed>("/notifications", { auth: true })
      .then((f) => {
        setFeed(f);
        announceUnread(f.unread);
      })
      .catch((e: ApiError) => setError(e.message));
    api<Prefs>("/notifications/prefs", { auth: true })
      .then(setPrefs)
      .catch((e: ApiError) => setError(e.message));
  }, []);

  useEffect(() => {
    if (session) load();
  }, [session, load]);

  async function readAll() {
    setBusy("all");
    try {
      await api("/notifications/read-all", { method: "POST", auth: true });
      setFeed((f) => f && { ...f, unread: 0, notifications: f.notifications.map((n) => ({ ...n, read: true })) });
      announceUnread(0);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(null);
    }
  }

  async function older() {
    if (!feed?.next_before) return;
    setBusy("older");
    try {
      const more = await api<Feed>(`/notifications?before=${feed.next_before}`, { auth: true });
      setFeed({ ...more, notifications: [...feed.notifications, ...more.notifications] });
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(null);
    }
  }

  async function open(notice: Notice) {
    if (!notice.read) {
      await api(`/notifications/${notice.id}/read`, { method: "POST", auth: true }).catch(() => undefined); // best effort
      announceUnread(Math.max(0, (feed?.unread ?? 1) - 1));
    }
    if (notice.link) router.push(notice.link);
  }

  async function choose(pref: Pref, change: Partial<Pick<Pref, "in_app" | "email">>) {
    const next = { event_type: pref.event_type, in_app: pref.in_app, email: pref.email, ...change };
    setBusy(pref.event_type);
    try {
      setPrefs(await api<Prefs>("/notifications/prefs", { method: "PUT", auth: true, body: next }));
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(null);
    }
  }

  if (!session) return <PageLoading />;
  const unread = feed?.unread ?? 0;

  return (
    <AppShell session={session} variant={session.user.role === "admin" ? "admin" : "member"}>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Notifications</h1>
          <p className="mt-1 text-sm text-muted">
            {feed === null ? "Loading…" : unread ? `${unread} unread` : "You're all caught up."}
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            variant="secondary"
            onClick={() => {
              setError(null);
              load();
            }}
          >
            Refresh
          </Button>
          <Button disabled={unread === 0 || busy !== null} loading={busy === "all"} onClick={readAll}>
            Mark all as read
          </Button>
        </div>
      </div>

      {error && (
        <div className="mt-4">
          <Alert>{error}</Alert>
        </div>
      )}

      <Card className="mt-5 max-w-3xl divide-y divide-line">
        {feed !== null && feed.notifications.length === 0 && (
          <p className="px-5 py-8 text-center text-sm text-muted">Nothing yet. When someone shares a link with you or changes one of yours, it shows here.</p>
        )}
        {feed?.notifications.map((n) => (
          <button
            key={n.id}
            onClick={() => open(n)}
            className={`flex w-full items-start gap-3 px-5 py-4 text-left hover:bg-gray-50 ${n.read ? "" : "bg-brand-soft/40"}`}
          >
            <span aria-hidden className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${n.read ? "bg-transparent" : "bg-brand"}`} />
            <span className="min-w-0 flex-1">
              <span className={`block text-sm ${n.read ? "text-ink" : "font-semibold text-ink"}`}>{n.title}</span>
              {n.body && <span className="mt-0.5 block text-sm text-muted">{n.body}</span>}
              <span className="mt-1 block text-xs text-muted">
                {formatDate(n.created_at)}
                {n.read ? "" : " · unread"}
              </span>
            </span>
          </button>
        ))}
        {feed?.next_before && (
          <div className="px-5 py-3 text-center">
            <Button variant="secondary" loading={busy === "older"} onClick={older}>
              Show older
            </Button>
          </div>
        )}
      </Card>

      <Card className="mt-8 max-w-3xl overflow-x-auto">
        <div className="px-5 pt-5">
          <h2 className="font-semibold">How you hear about things</h2>
          <p className="mt-1 text-sm text-muted">Each kind can show here, come by email, both or neither. Saved as you click.</p>
        </div>
        <table className="mt-3 w-full text-sm">
          <thead className="border-y border-line text-left text-xs font-semibold uppercase tracking-wide text-muted">
            <tr>
              <th className="px-5 py-2.5">When</th>
              <th className="px-5 py-2.5 text-center">In the app</th>
              <th className="px-5 py-2.5 text-center">Email</th>
            </tr>
          </thead>
          <tbody>
            {prefs?.prefs.map((p) => (
              <tr key={p.event_type} className="border-b border-line">
                <td className="px-5 py-3">{p.label}</td>
                <td className="px-5 py-3 text-center">
                  <input
                    type="checkbox"
                    aria-label={`${p.label}: in the app`}
                    checked={p.in_app}
                    disabled={busy !== null}
                    onChange={(e) => choose(p, { in_app: e.target.checked })}
                    className="h-4 w-4 accent-brand"
                  />
                </td>
                <td className="px-5 py-3 text-center">
                  <input
                    type="checkbox"
                    aria-label={`${p.label}: by email`}
                    checked={p.email}
                    disabled={busy !== null}
                    onChange={(e) => choose(p, { email: e.target.checked })}
                    className="h-4 w-4 accent-brand"
                  />
                </td>
              </tr>
            ))}
            {prefs?.always_on.map((p) => (
              <tr key={p.event_type} className="border-b border-line last:border-0 text-muted">
                <td className="px-5 py-3">
                  {p.label}
                  <span className="block text-xs">Always emailed: they keep your account safe.</span>
                </td>
                <td className="px-5 py-3 text-center">—</td>
                <td className="px-5 py-3 text-center">
                  <input type="checkbox" aria-label={`${p.label}: always emailed`} checked disabled className="h-4 w-4 accent-brand" />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </AppShell>
  );
}
