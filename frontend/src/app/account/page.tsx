"use client";

// Account: who you are, straight from GET /auth/me (the API reads it from your session cookie).
//   "Sign out everywhere" → POST /auth/logout-everywhere: ends every session of yours, on every browser.

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { clearSession, describeSignIn, type SignedIn, type User } from "@/lib/session";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, ButtonLink, Card, PageLoading, RoleBadge } from "@/components/ui";

export default function AccountPage() {
  const session = useSession();
  const router = useRouter();
  const [me, setMe] = useState<SignedIn | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    if (!session) return;
    api<SignedIn>("/auth/me", { auth: true })
      .then(setMe)
      .catch((e: ApiError) => setError(e.message));
  }, [session]);

  async function signOutEverywhere() {
    setLeaving(true);
    try {
      await api("/auth/logout-everywhere", { method: "POST", auth: true });
      clearSession();
      router.replace("/login");
    } catch (e) {
      setError((e as ApiError).message);
      setLeaving(false);
    }
  }

  if (!session) return <PageLoading />;

  return (
    <AppShell session={session} variant="member">
      <h1 className="text-3xl font-bold">Account</h1>
      <p className="mt-1 text-sm text-muted">From GET /auth/me, which reads your session cookie.</p>
      {error && <div className="mt-4"><Alert>{error}</Alert></div>}
      {me && <Profile user={me.user} />}
      {me && (
        <Card className="mt-6 max-w-2xl p-5">
          <h2 className="font-semibold">This session</h2>
          <p className="mt-1 text-sm text-muted">
            Signed in {describeSignIn(me.session.signed_in_with)}. It ends {new Date(me.session.expires_at).toLocaleString()}, or
            after {me.session.idle_minutes} minutes without using Snip.
          </p>
          <Button variant="secondary" className="mt-4" loading={leaving} onClick={signOutEverywhere}>
            Sign out everywhere
          </Button>
        </Card>
      )}
      <Card className="mt-6 max-w-2xl p-5">
        <h2 className="font-semibold">Password</h2>
        <p className="mt-1 text-sm text-muted">
          We&apos;ll email a code to your work email. Saving a new password signs you out on every browser.
        </p>
        <ButtonLink href="/forgot-password" variant="secondary" className="mt-4">
          Change password
        </ButtonLink>
      </Card>
    </AppShell>
  );
}

/** Who you are: name, work email, company, role. */
function Profile({ user: me }: { user: User }) {
  return (
    <Card className="mt-6 max-w-2xl divide-y divide-line text-sm">
      {[
        ["Full name", me.full_name],
        ["Work email", me.email],
        ["Company", me.company],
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
  );
}
