"use client";

// Snip Cloud: the company's projects. Each project is one app that offers "Login with Snip".
//   GET /cloud/projects → the list (admins and coordinators only)

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { ProjectSummary } from "@/lib/cloud";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { rolesFor } from "@/lib/permissions";
import { AppShell } from "@/components/AppShell";
import { Alert, ButtonLink, Card, PageLoading } from "@/components/ui";

export default function CloudProjectsPage() {
  const session = useSession({ roles: rolesFor("use_snip_cloud") });
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!session) return;
    api<{ projects: ProjectSummary[] }>("/cloud/projects", { auth: true })
      .then((data) => setProjects(data.projects))
      .catch((e: ApiError) => setError(e.message));
  }, [session]);

  if (!session) return <PageLoading />;

  return (
    <AppShell session={session} variant="cloud">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Projects</h1>
          <p className="mt-1 text-sm text-muted">
            Apps that let {session.user.company} people sign in with their Snip account. Each one gets a client ID and a
            client secret.
          </p>
        </div>
        <ButtonLink href="/cloud/new">+ New project</ButtonLink>
      </div>

      {error && (
        <div className="mt-6">
          <Alert>{error}</Alert>
        </div>
      )}

      {projects === null && !error && <p className="mt-8 text-sm text-muted">Loading…</p>}

      {projects?.length === 0 && (
        <Card className="mt-6 p-10 text-center">
          <p className="font-semibold">No projects yet</p>
          <p className="mt-1 text-sm text-muted">Make one to get a client ID and secret for your app&apos;s &quot;Login with Snip&quot; button.</p>
          <div className="mt-4">
            <ButtonLink href="/cloud/new">Create a project</ButtonLink>
          </div>
        </Card>
      )}

      {projects && projects.length > 0 && (
        <div className="mt-6 grid grid-cols-2 gap-4">
          {projects.map((p) => (
            <Link key={p.client_id} href={`/cloud/projects/${p.client_id}`}>
              <Card className="p-5 transition hover:border-brand">
                <p className="text-lg font-semibold">{p.name}</p>
                <p className="mt-1 font-mono text-xs text-muted">{p.client_id}</p>
                <p className="mt-4 text-sm text-muted">
                  {p.members} {p.members === 1 ? "person" : "people"} allowed · {p.redirect_uris}{" "}
                  {p.redirect_uris === 1 ? "address" : "addresses"} · made {formatDate(p.created_at)}
                </p>
              </Card>
            </Link>
          ))}
        </div>
      )}
    </AppShell>
  );
}
