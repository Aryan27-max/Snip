"use client";

// Design page 3: the admin's Users page.
//   GET  /users            → everyone in the admin's company, each with a status
//   POST /invites/resend   → "Resend invite" (a new 48-hour link; the old one stops working)

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { formatDate, ROLE_INFO, timeLeft } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, ButtonLink, Card, PageLoading, RoleBadge, StatusBadge } from "@/components/ui";

type Row = {
  id: number;
  full_name: string;
  username: string;
  personal_email: string;
  company_email: string | null;
  role: string;
  status: "active" | "waiting" | "expired";
  is_you: boolean;
  invited_by: string | null;
  created_at: string | null;
  activated_at: string | null;
  link_expires_at: string | null;
};

const ROLES = ["maintainer", "user", "viewer"] as const;

export default function UsersPage() {
  const session = useSession({ adminOnly: true });
  const [users, setUsers] = useState<Row[] | null>(null);
  const [filter, setFilter] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [reload, setReload] = useState(0); // bump it to fetch the list again

  useEffect(() => {
    if (!session) return;
    api<{ users: Row[] }>("/users", { auth: true })
      .then((data) => setUsers(data.users))
      .catch((e: ApiError) => setNotice({ tone: "error", text: e.message }));
  }, [session, reload]);

  async function resend(user: Row) {
    setBusy(user.username);
    setNotice(null);
    try {
      const result = await api<{ message: string }>("/invites/resend", { method: "POST", auth: true, body: { username: user.username } });
      setNotice({ tone: "success", text: `${user.full_name}: ${result.message}` });
      setReload((n) => n + 1);
    } catch (e) {
      setNotice({ tone: "error", text: (e as ApiError).message });
    } finally {
      setBusy(null);
    }
  }

  if (!session) return <PageLoading />;

  const all = users ?? [];
  const count = (status: Row["status"]) => all.filter((u) => u.status === status).length;
  const needle = search.trim().toLowerCase();
  const shown = all.filter(
    (u) =>
      (filter === "all" || u.role === filter) &&
      (!needle || [u.full_name, u.username, u.personal_email, u.company_email ?? ""].some((v) => v.toLowerCase().includes(needle))),
  );
  const domain = session.user.company_email?.split("@")[1];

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

      {/* ---------- The status counts ---------- */}
      <div className="mt-6 grid grid-cols-3 gap-4">
        <StatCard label="Active" value={count("active")} style="border-line bg-white" />
        <StatCard label="Waiting for activation" value={count("waiting")} style="border-amber-200 bg-amber-50 text-amber-900" />
        <StatCard label="Invite link expired" value={count("expired")} style="border-red-200 bg-red-50 text-red-800" />
      </div>

      {/* ---------- Role filter and search ---------- */}
      <div className="mt-6 flex items-center justify-between gap-4">
        <div className="flex rounded-lg border border-line bg-gray-100 p-1 text-sm">
          {["all", ...ROLES].map((role) => {
            const n = role === "all" ? all.length : all.filter((u) => u.role === role).length;
            return (
              <button
                key={role}
                onClick={() => setFilter(role)}
                className={`rounded-md px-3 py-1.5 capitalize ${filter === role ? "bg-white font-semibold shadow-sm" : "text-muted"}`}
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
              <th className="px-5 py-3">Activated</th>
              <th className="px-5 py-3" />
            </tr>
          </thead>
          <tbody>
            {users === null && (
              <tr>
                <td colSpan={5} className="px-5 py-8 text-center text-muted">
                  Loading…
                </td>
              </tr>
            )}
            {users !== null && shown.length === 0 && (
              <tr>
                <td colSpan={5} className="px-5 py-8 text-center text-muted">
                  No one matches.
                </td>
              </tr>
            )}
            {shown.map((u) => (
              <tr
                key={u.id}
                className={`border-b border-line last:border-0 ${u.status === "waiting" ? "bg-amber-50/50" : u.status === "expired" ? "bg-red-50/50" : ""}`}
              >
                <td className="px-5 py-3.5">
                  <p className="font-semibold">
                    {u.full_name} {u.is_you && <span className="font-normal text-muted">(you)</span>}
                  </p>
                  <p className="text-xs text-muted">
                    {u.company_email ?? <span className="italic">no company email yet</span>} · {u.personal_email}
                  </p>
                </td>
                <td className="px-5 py-3.5">
                  <RoleBadge role={u.role} />
                </td>
                <td className="px-5 py-3.5">
                  <StatusBadge status={u.status} />
                  {u.status === "waiting" && <p className="mt-1 text-xs text-amber-800">Invite link expires {timeLeft(u.link_expires_at)}</p>}
                  {u.status === "expired" && <p className="mt-1 text-xs text-red-700">Send a new link so they can join</p>}
                  {u.invited_by && <p className="mt-0.5 text-xs text-muted">Invited by {u.invited_by}</p>}
                </td>
                <td className="px-5 py-3.5 text-muted">{u.activated_at ? formatDate(u.activated_at) : "Never"}</td>
                <td className="px-5 py-3.5 text-right">
                  {u.status !== "active" && (
                    <Button
                      variant={u.status === "expired" ? "primary" : "secondary"}
                      className="!py-1.5"
                      loading={busy === u.username}
                      onClick={() => resend(u)}
                    >
                      {u.status === "expired" ? "Send new invite" : "Resend invite"}
                    </Button>
                  )}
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
            <p className={`font-semibold ${role === "maintainer" ? "text-brand" : ""}`}>{ROLE_INFO[role].title}</p>
            <p className="mt-1 text-sm text-muted">{ROLE_INFO[role].text}</p>
          </Card>
        ))}
      </div>
    </AppShell>
  );
}

function StatCard({ label, value, style }: { label: string; value: number; style: string }) {
  return (
    <div className={`rounded-xl border p-4 ${style}`}>
      <p className="text-sm">{label}</p>
      <p className="mt-1 text-3xl font-bold">{value}</p>
    </div>
  );
}
