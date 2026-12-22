"use client";

// Design page 3: the admin's Users page (PRD v1.1 section 05).
//   GET  /users                          → everyone in the admin's company, each with a status
// The buttons each status shows (the backend checks the same rules: routes/org/users.py):
//   active          → Send reset link · Disable        (and a role picker)
//   invite_sent     → Resend · Revoke
//   invite_expired  → Resend · Revoke
//   invite_revoked  → Invite again
//   disabled        → Enable
// Each is POST /users/{id}/<action>.

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { EXPIRY_CHOICES, formatDate, NOTE_MAX, ROLE_INFO, timeLeft, type ExpiryHours } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { INVITABLE_ROLES } from "@/lib/permissions";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, ButtonLink, Card, PageLoading, RoleBadge, StatusBadge } from "@/components/ui";

type Status = "active" | "invite_sent" | "invite_expired" | "invite_revoked" | "disabled";

type Row = {
  id: number;
  full_name: string;
  email: string;
  role: string;
  status: Status;
  is_you: boolean;
  invited_by: string | null;
  created_at: string | null;
  activated_at: string | null;
  last_sign_in_at: string | null;
  link_expires_at: string | null;
  resends_left: number | null;
  disabled_at: string | null;
  disabled_by: string | null;
  disabled_reason: string | null;
};

const ROLES = INVITABLE_ROLES;

// The five counts at the top; clicking one shows only those people.
const STATS: { status: Status; label: string; style: string }[] = [
  { status: "active", label: "Active", style: "border-line bg-white" },
  { status: "invite_sent", label: "Invite sent", style: "border-amber-200 bg-amber-50 text-amber-900" },
  { status: "invite_expired", label: "Invite expired", style: "border-red-200 bg-red-50 text-red-800" },
  { status: "invite_revoked", label: "Invite revoked", style: "border-line bg-gray-50 text-muted" },
  { status: "disabled", label: "Disabled", style: "border-gray-300 bg-gray-100 text-gray-700" },
];

const ROW_TINT: Partial<Record<Status, string>> = {
  invite_sent: "bg-amber-50/40",
  invite_expired: "bg-red-50/40",
  disabled: "bg-gray-50 text-muted",
};

// A dialog that's open: disabling someone (asks for a reason) or inviting them again (expiry and note).
type Dialog = { kind: "disable"; user: Row } | { kind: "invite-again"; user: Row } | null;

export default function UsersPage() {
  const session = useSession({ adminOnly: true });
  const [users, setUsers] = useState<Row[] | null>(null);
  const [roleFilter, setRoleFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<Status | null>(null);
  const [search, setSearch] = useState("");
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null); // "<id>:<action>" while a button is working
  const [dialog, setDialog] = useState<Dialog>(null);
  const [reload, setReload] = useState(0); // bump it to fetch the list again

  useEffect(() => {
    if (!session) return;
    api<{ users: Row[] }>("/users", { auth: true })
      .then((data) => setUsers(data.users))
      .catch((e: ApiError) => setNotice({ tone: "error", text: e.message }));
  }, [session, reload]);

  /** Runs POST /users/{id}/{action}, then shows the answer and reloads the list. True if it worked. */
  async function act(user: Row, action: string, body?: object): Promise<boolean> {
    setBusy(`${user.id}:${action}`);
    setNotice(null);
    try {
      const result = await api<{ message: string }>(`/users/${user.id}/${action}`, { method: "POST", auth: true, body });
      setNotice({ tone: "success", text: result.message });
      setReload((n) => n + 1);
      return true;
    } catch (e) {
      setNotice({ tone: "error", text: (e as ApiError).message });
      return false;
    } finally {
      setBusy(null);
    }
  }

  if (!session) return <PageLoading />;

  const all = users ?? [];
  const needle = search.trim().toLowerCase();
  const shown = all.filter(
    (u) =>
      (roleFilter === "all" || u.role === roleFilter) &&
      (!statusFilter || u.status === statusFilter) &&
      (!needle || [u.full_name, u.email].some((v) => v.toLowerCase().includes(needle))),
  );
  const domain = session.user.email.split("@")[1];
  const working = (u: Row, action: string) => busy === `${u.id}:${action}`;

  return (
    <AppShell session={session} variant="admin">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Users</h1>
          <p className="mt-1 text-sm text-muted">
            Everyone with an <span className="font-mono">@{domain}</span> email in {session.user.company}. New people get an
            invite link and set their own password.
          </p>
        </div>
        <ButtonLink href="/admin/users/new">+ Invite user</ButtonLink>
      </div>

      {/* ---------- The five status counts (click to filter) ---------- */}
      <div className="mt-6 grid grid-cols-5 gap-3">
        {STATS.map(({ status, label, style }) => {
          const on = statusFilter === status;
          return (
            <button
              key={status}
              onClick={() => setStatusFilter(on ? null : status)}
              aria-pressed={on}
              className={`rounded-xl border p-4 text-left transition ${style} ${on ? "ring-2 ring-brand" : "hover:shadow-sm"}`}
            >
              <p className="text-sm">{label}</p>
              <p className="mt-1 text-3xl font-bold">{all.filter((u) => u.status === status).length}</p>
            </button>
          );
        })}
      </div>

      {/* ---------- Role filter and search ---------- */}
      <div className="mt-6 flex items-center justify-between gap-4">
        <div className="flex rounded-lg border border-line bg-gray-100 p-1 text-sm">
          {["all", "admin", ...ROLES].map((role) => {
            const n = role === "all" ? all.length : all.filter((u) => u.role === role).length;
            return (
              <button
                key={role}
                onClick={() => setRoleFilter(role)}
                className={`rounded-md px-3 py-1.5 capitalize ${roleFilter === role ? "bg-white font-semibold shadow-sm" : "text-muted"}`}
              >
                {role === "all" ? "All" : `${role}s`} · {n}
              </button>
            );
          })}
        </div>
        <input
          placeholder="Search name or email"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="w-72 rounded-lg border border-line bg-white px-3 py-2 text-sm outline-none focus:border-brand"
        />
      </div>

      {notice && (
        <div className="mt-4">
          <Alert tone={notice.tone}>{notice.text}</Alert>
        </div>
      )}

      {/* ---------- The table ---------- */}
      <Card className="mt-4 overflow-hidden">
        <table className="w-full text-sm">
          <thead className="border-b border-line text-left text-xs font-semibold uppercase tracking-wide text-muted">
            <tr>
              <th className="px-5 py-3">User</th>
              <th className="px-5 py-3">Role</th>
              <th className="px-5 py-3">Status</th>
              <th className="px-5 py-3">Last sign-in</th>
              <th className="px-5 py-3" />
            </tr>
          </thead>
          <tbody>
            {users === null && <EmptyRow text="Loading…" />}
            {users !== null && shown.length === 0 && <EmptyRow text="No one matches." />}
            {shown.map((u) => (
              <tr key={u.id} className={`border-b border-line last:border-0 ${ROW_TINT[u.status] ?? ""}`}>
                <td className="px-5 py-3.5">
                  <p className="font-semibold text-ink">
                    {u.full_name} {u.is_you && <span className="font-normal text-muted">(you)</span>}
                  </p>
                  <p className="text-xs text-muted">{u.email}</p>
                </td>

                <td className="px-5 py-3.5">
                  {u.role !== "admin" && !u.is_you && u.status !== "disabled" ? (
                    <select
                      aria-label={`Role of ${u.full_name}`}
                      value={u.role}
                      disabled={busy !== null}
                      onChange={(e) => act(u, "role", { role: e.target.value })}
                      className="rounded-md border border-line bg-white px-2 py-1 text-xs font-semibold capitalize"
                    >
                      {ROLES.map((role) => (
                        <option key={role} value={role}>
                          {role}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <RoleBadge role={u.role} />
                  )}
                </td>

                <td className="px-5 py-3.5">
                  <StatusBadge status={u.status} />
                  <StatusDetail user={u} />
                </td>

                <td className="px-5 py-3.5 text-muted">
                  {u.last_sign_in_at ? formatDate(u.last_sign_in_at) : "Never"}
                </td>

                <td className="px-5 py-3.5">
                  <div className="flex justify-end gap-2 whitespace-nowrap">
                    {u.status === "active" && !u.is_you && (
                      <>
                        <Button variant="secondary" className="!py-1.5" loading={working(u, "reset-link")} onClick={() => act(u, "reset-link")}>
                          Send reset link
                        </Button>
                        <Button variant="danger" className="!py-1.5" onClick={() => setDialog({ kind: "disable", user: u })}>
                          Disable
                        </Button>
                      </>
                    )}
                    {(u.status === "invite_sent" || u.status === "invite_expired") && (
                      <>
                        <Button
                          variant={u.status === "invite_expired" ? "primary" : "secondary"}
                          className="!py-1.5"
                          loading={working(u, "resend")}
                          disabled={u.resends_left === 0}
                          title={u.resends_left === 0 ? "5 resends used in the last 24 hours" : undefined}
                          onClick={() => act(u, "resend")}
                        >
                          Resend
                        </Button>
                        <Button variant="danger" className="!py-1.5" loading={working(u, "revoke")} onClick={() => act(u, "revoke")}>
                          Revoke
                        </Button>
                      </>
                    )}
                    {u.status === "invite_revoked" && (
                      <Button variant="secondary" className="!py-1.5" onClick={() => setDialog({ kind: "invite-again", user: u })}>
                        Invite again
                      </Button>
                    )}
                    {u.status === "disabled" && (
                      <Button variant="secondary" className="!py-1.5" loading={working(u, "enable")} onClick={() => act(u, "enable")}>
                        Enable
                      </Button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

      {/* ---------- What each role can do ---------- */}
      <div className="mt-6 grid grid-cols-3 gap-4">
        {ROLES.map((role) => (
          <Card key={role} className="p-4">
            <p className={`font-semibold ${role === "coordinator" ? "text-brand" : ""}`}>{ROLE_INFO[role].title}</p>
            <p className="mt-1 text-sm text-muted">{ROLE_INFO[role].text}</p>
          </Card>
        ))}
      </div>

      {dialog?.kind === "disable" && (
        <DisableDialog
          user={dialog.user}
          busy={busy !== null}
          onCancel={() => setDialog(null)}
          onConfirm={async (reason) => (await act(dialog.user, "disable", { reason })) && setDialog(null)}
        />
      )}
      {dialog?.kind === "invite-again" && (
        <InviteAgainDialog
          user={dialog.user}
          busy={busy !== null}
          onCancel={() => setDialog(null)}
          onConfirm={async (body) => (await act(dialog.user, "invite-again", body)) && setDialog(null)}
        />
      )}
    </AppShell>
  );
}

/** The small grey line under a status badge. */
function StatusDetail({ user: u }: { user: Row }) {
  const line = "mt-1 text-xs";
  switch (u.status) {
    case "invite_sent":
      return (
        <p className={`${line} text-amber-800`}>
          Link expires {timeLeft(u.link_expires_at)}
          {u.invited_by && ` · by ${u.invited_by}`}
        </p>
      );
    case "invite_expired":
      return <p className={`${line} text-red-700`}>Resend so they can join{u.resends_left !== null && ` · ${u.resends_left} resends left today`}</p>;
    case "invite_revoked":
      return <p className={`${line} text-muted`}>The link no longer works</p>;
    case "disabled":
      return (
        <p className={`${line} text-muted`}>
          By {u.disabled_by ?? "an admin"} · {formatDate(u.disabled_at)}
          {u.disabled_reason && ` · ${u.disabled_reason}`}
        </p>
      );
    default:
      return u.activated_at ? <p className={`${line} text-muted`}>Joined {formatDate(u.activated_at)}</p> : null;
  }
}

function EmptyRow({ text }: { text: string }) {
  return (
    <tr>
      <td colSpan={5} className="px-5 py-8 text-center text-muted">
        {text}
      </td>
    </tr>
  );
}

/** A centred box over a dimmed page. Escape or the backdrop closes it. */
function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  useEffect(() => {
    const close = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label={title} className="w-full max-w-md rounded-xl bg-white p-6 shadow-xl" onClick={(e) => e.stopPropagation()}>
        <h2 className="text-lg font-bold">{title}</h2>
        {children}
      </div>
    </div>
  );
}

function DisableDialog({ user, busy, onCancel, onConfirm }: { user: Row; busy: boolean; onCancel: () => void; onConfirm: (reason: string) => void }) {
  const [reason, setReason] = useState("");
  return (
    <Modal title={`Disable ${user.full_name}?`} onClose={onCancel}>
      <ul className="mt-3 space-y-1 text-sm text-muted">
        <li>• They&apos;re signed out everywhere, right now.</li>
        <li>• They can&apos;t sign in any way: password, code, Google or Login with Snip.</li>
        <li>• Nothing of theirs is deleted. You can enable them again later, with the same role.</li>
      </ul>
      <label htmlFor="reason" className="mb-1.5 mt-5 block text-sm font-semibold">
        Reason <span className="font-normal text-muted">(optional, shown on this page)</span>
      </label>
      <input
        id="reason"
        value={reason}
        maxLength={200}
        onChange={(e) => setReason(e.target.value)}
        placeholder="e.g. Left the company"
        className="w-full rounded-lg border border-line px-3 py-2.5 text-sm outline-none focus:border-brand"
        autoFocus
      />
      <div className="mt-6 flex justify-end gap-3">
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
        <Button variant="danger" loading={busy} onClick={() => onConfirm(reason)}>
          Disable {user.full_name.split(" ")[0]}
        </Button>
      </div>
    </Modal>
  );
}

function InviteAgainDialog({ user, busy, onCancel, onConfirm }: {
  user: Row;
  busy: boolean;
  onCancel: () => void;
  onConfirm: (body: { expires_hours: ExpiryHours; note: string }) => void;
}) {
  const [hours, setHours] = useState<ExpiryHours>(48);
  const [note, setNote] = useState("");
  return (
    <Modal title={`Invite ${user.full_name} again`} onClose={onCancel}>
      <p className="mt-2 text-sm text-muted">
        A new link goes to <b className="text-ink">{user.email}</b>, as a <b className="text-ink">{user.role}</b>.
      </p>
      <p className="mb-1.5 mt-5 text-sm font-semibold">Link expires after</p>
      <div className="flex gap-2">
        {EXPIRY_CHOICES.map((choice) => (
          <button
            key={choice.hours}
            type="button"
            aria-pressed={hours === choice.hours}
            onClick={() => setHours(choice.hours)}
            className={`flex-1 rounded-lg border px-3 py-2 text-sm ${hours === choice.hours ? "border-brand bg-brand-soft font-semibold" : "border-line"}`}
          >
            {choice.label}
          </button>
        ))}
      </div>
      <label htmlFor="note" className="mb-1.5 mt-5 block text-sm font-semibold">
        Note <span className="font-normal text-muted">(optional)</span>
      </label>
      <textarea
        id="note"
        value={note}
        maxLength={NOTE_MAX}
        rows={3}
        onChange={(e) => setNote(e.target.value)}
        className="w-full rounded-lg border border-line px-3 py-2.5 text-sm outline-none focus:border-brand"
      />
      <div className="mt-6 flex justify-end gap-3">
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
        <Button loading={busy} onClick={() => onConfirm({ expires_hours: hours, note })}>
          Send invite
        </Button>
      </div>
    </Modal>
  );
}
