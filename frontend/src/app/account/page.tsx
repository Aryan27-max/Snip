"use client";

// Account: who you are, straight from GET /auth/me (the API reads it from your token).

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { User } from "@/lib/session";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, ButtonLink, Card, PageLoading, RoleBadge } from "@/components/ui";

export default function AccountPage() {
  const session = useSession();
  const [me, setMe] = useState<User | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!session) return;
    api<{ user: User }>("/auth/me", { auth: true })
      .then((r) => setMe(r.user))
      .catch((e: ApiError) => setError(e.message));
  }, [session]);

  if (!session) return <PageLoading />;

  return (
    <AppShell session={session} variant="member">
      <h1 className="text-3xl font-bold">Account</h1>
      <p className="mt-1 text-sm text-muted">From GET /auth/me, which reads your token.</p>
      {error && <div className="mt-4"><Alert>{error}</Alert></div>}
      {me && (
        <Card className="mt-6 max-w-2xl divide-y divide-line text-sm">
          {[
            ["Full name", me.full_name],
            ["Username", `@${me.username}`],
            ["Login email", me.company_email ?? "—"],
            ["Personal email", me.personal_email],
            ["Workspace", me.company],
            ["Tenant ID", me.tenant_id],
          ].map(([label, value]) => (
            <div key={label} className="flex justify-between gap-6 px-5 py-4">
              <span className="text-muted">{label}</span>
              <span className={`text-right font-semibold ${label === "Tenant ID" ? "font-mono text-xs" : ""}`}>{value}</span>
            </div>
          ))}
          <div className="flex justify-between px-5 py-4">
            <span className="text-muted">Role</span>
            <RoleBadge role={me.role} />
          </div>
        </Card>
      )}
      <Card className="mt-6 max-w-2xl p-5">
        <h2 className="font-semibold">Password</h2>
        <p className="mt-1 text-sm text-muted">We&apos;ll email a reset link to your personal email. It works for 15 minutes.</p>
        <ButtonLink href="/forgot-password" variant="secondary" className="mt-4">
          Change password
        </ButtonLink>
      </Card>
    </AppShell>
  );
}
