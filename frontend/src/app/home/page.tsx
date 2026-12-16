"use client";

// Design page 10: Home, after signing in.
// "Your access" asks each RBAC route (GET /rbac/admin, /rbac/coordinator, /rbac/member, /rbac/viewer)
// with your session and shows which ones let you in. That's the role check, live.

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { ROLES } from "@/lib/permissions";
import { ROLE_INFO } from "@/lib/rules";
import { describeSignIn } from "@/lib/session";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Card, PageLoading } from "@/components/ui";

const AREAS = ROLES; // one test area per role
type Result = { ok: boolean; text: string };

export default function HomePage() {
  const session = useSession();
  const [access, setAccess] = useState<Record<string, Result>>({});
  const [welcomeOpen, setWelcomeOpen] = useState(true);

  useEffect(() => {
    if (!session) return;
    for (const area of AREAS) {
      api<{ message: string }>(`/rbac/${area}`, { auth: true })
        .then((r) => setAccess((prev) => ({ ...prev, [area]: { ok: true, text: r.message } })))
        .catch((e: ApiError) => setAccess((prev) => ({ ...prev, [area]: { ok: false, text: `${e.status} ${e.error}: ${e.message}` } })));
    }
  }, [session]);

  if (!session) return <PageLoading />;
  const { user } = session;
  const firstName = user.full_name.split(" ")[0];

  return (
    <AppShell session={session} variant="member">
      {welcomeOpen && (
        <div className="mb-6 flex items-center justify-between rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
          <span>
            ✓ You&apos;re signed in {describeSignIn(session.via)}.
            {session.via === "invite" && (
              <span className="ml-2 rounded-full border border-emerald-300 bg-white px-2 py-0.5 text-xs font-semibold">
                ✓ {user.email} verified
              </span>
            )}
          </span>
          <button onClick={() => setWelcomeOpen(false)} aria-label="Close" className="px-2 text-lg leading-none">
            ×
          </button>
        </div>
      )}

      <h1 className="text-3xl font-bold">Welcome, {firstName}</h1>
      <p className="mt-1 text-sm text-muted">
        You&apos;re {user.role === "admin" ? "an" : "a"} <b className="capitalize text-ink">{user.role}</b> of {user.company}:{" "}
        {ROLE_INFO[user.role].text.charAt(0).toLowerCase() + ROLE_INFO[user.role].text.slice(1)}
      </p>

      <div className="mt-6 grid grid-cols-[1fr_320px] gap-6">
        {/* ---------- Your access: the live RBAC check ---------- */}
        <Card className="p-6">
          <h2 className="font-semibold">Your access</h2>
          <p className="mt-1 text-sm text-muted">Each area asks the API with your session. Your role decides which ones open.</p>
          <ul className="mt-4 divide-y divide-line">
            {AREAS.map((area) => {
              const result = access[area];
              return (
                <li key={area} className="flex items-start gap-3 py-3">
                  <span
                    className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                      !result ? "bg-gray-100 text-muted" : result.ok ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-700"
                    }`}
                  >
                    {!result ? "…" : result.ok ? "✓" : "✕"}
                  </span>
                  <div className="min-w-0">
                    <p className="font-semibold">
                      <span className="capitalize">{area}</span> area <span className="font-mono text-xs font-normal text-muted">GET /rbac/{area}</span>
                    </p>
                    <p className="text-sm text-muted" data-testid={`access-${area}`}>
                      {result ? result.text : "Checking…"}
                    </p>
                  </div>
                </li>
              );
            })}
          </ul>
        </Card>

        {/* ---------- Getting started ---------- */}
        <Card className="h-fit p-5">
          <h2 className="font-semibold">Getting started</h2>
          <p className="mt-1 text-xs text-muted">3 of 3 done</p>
          <ul className="mt-4 space-y-3 text-sm">
            <li>✓ Opened your invite link</li>
            <li>✓ Set your own password</li>
            <li>✓ Signed in {describeSignIn(session.via)}</li>
          </ul>
          <div className="mt-5 rounded-lg bg-page p-3 text-xs">
            <p className="text-muted">Your work email</p>
            <p className="mt-0.5 font-mono font-semibold">{user.email}</p>
          </div>
        </Card>
      </div>
    </AppShell>
  );
}
