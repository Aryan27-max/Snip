"use client";

// The admin's company (tenant): GET /companies/me. (Workspaces, the groups of links, are a different thing: /workspaces.)

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, Card, PageLoading } from "@/components/ui";

type Company = {
  name: string;
  domain: string;
  tenant_id: string;
  created_at: string | null;
  active_users: number;
  pending_invites: number;
};

export default function CompanyPage() {
  const session = useSession({ adminOnly: true });
  const [company, setCompany] = useState<Company | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!session) return;
    api<Company>("/companies/me", { auth: true })
      .then(setCompany)
      .catch((e: ApiError) => setError(e.message));
  }, [session]);

  if (!session) return <PageLoading />;

  return (
    <AppShell session={session} variant="admin">
      <h1 className="text-3xl font-bold">Company</h1>
      <p className="mt-1 text-sm text-muted">Your company is one tenant. Nobody outside it can see its users.</p>
      {error && <div className="mt-4"><Alert>{error}</Alert></div>}
      {company && (
        <Card className="mt-6 max-w-2xl divide-y divide-line text-sm">
          <Row label="Name" value={company.name} />
          <Row label="Email domain" value={`@${company.domain}`} mono />
          <Row label="Tenant ID" value={company.tenant_id} mono hint="Your company's id. Every request is checked against it." />
          <Row label="Created" value={formatDate(company.created_at)} />
          <Row label="Active users" value={String(company.active_users)} />
          <Row label="Waiting for activation" value={String(company.pending_invites)} />
        </Card>
      )}
    </AppShell>
  );
}

function Row({ label, value, mono, hint }: { label: string; value: string; mono?: boolean; hint?: string }) {
  return (
    <div className="flex items-start justify-between gap-6 px-5 py-4">
      <div>
        <p className="text-muted">{label}</p>
        {hint && <p className="mt-0.5 text-xs text-muted">{hint}</p>}
      </div>
      <p className={`text-right font-semibold ${mono ? "font-mono text-xs" : ""}`}>{value}</p>
    </div>
  );
}
