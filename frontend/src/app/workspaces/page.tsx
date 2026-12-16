"use client";

// Workspaces (PRD FR-W3).
//   Coordinators: every workspace in the company, "+ New workspace", "Manage people" on their own ones.
//   Members and viewers: only the workspaces they've been added to, with their role there.
//   GET  /workspaces                    the list (the backend and Postgres decide what's in it)
//   POST /workspaces/{id}/take-over     a coordinator steps into a workspace that has no coordinator left

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { can, rolesFor } from "@/lib/permissions";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import type { Workspace, WorkspaceSummary } from "@/lib/workspaces";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, ButtonLink, Card, PageLoading, RoleBadge } from "@/components/ui";

export default function WorkspacesPage() {
  const session = useSession({ roles: rolesFor("see_workspaces") });
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  const load = useCallback(() => {
    api<{ workspaces: WorkspaceSummary[] }>("/workspaces", { auth: true })
      .then((data) => setWorkspaces(data.workspaces))
      .catch((e: ApiError) => setError(e.message));
  }, []);

  useEffect(() => {
    if (session) load();
  }, [session, load]);

  async function takeOver(id: number) {
    setBusy(id);
    setError(null);
    try {
      await api<Workspace>(`/workspaces/${id}/take-over`, { method: "POST", auth: true });
      load();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(null);
    }
  }

  if (!session) return <PageLoading />;
  const coordinator = can(session.user.role, "create_workspace");
  const live = workspaces?.filter((w) => !w.archived_at) ?? [];
  const archived = workspaces?.filter((w) => w.archived_at) ?? [];

  return (
    <AppShell session={session} variant="member">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Workspaces</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">
            {coordinator
              ? `You see every workspace in ${session.user.company}. You can create workspaces and add Members and Viewers to the ones you coordinate.`
              : workspaces
                ? `You're in ${live.length} of ${session.user.company}'s workspaces. Only coordinators create workspaces — ask one to add you to another.`
                : ""}
          </p>
        </div>
        {coordinator && <ButtonLink href="/workspaces/new">+ New workspace</ButtonLink>}
      </div>

      {error && (
        <div className="mt-6">
          <Alert>{error}</Alert>
        </div>
      )}

      {workspaces === null && !error && <p className="mt-8 text-sm text-muted">Loading…</p>}

      {workspaces && live.length === 0 && (
        <Card className="mt-6 p-10 text-center">
          <p className="font-semibold">No workspaces yet</p>
          <p className="mt-1 text-sm text-muted">
            {coordinator ? "A workspace groups links for one team or campaign." : "When a coordinator adds you to a workspace, it shows up here."}
          </p>
          {coordinator && (
            <div className="mt-4">
              <ButtonLink href="/workspaces/new">Create a workspace</ButtonLink>
            </div>
          )}
        </Card>
      )}

      {live.length > 0 && (
        <div className="mt-6 grid grid-cols-2 gap-4">
          {live.map((w) => (
            <WorkspaceCard key={w.id} workspace={w} busy={busy === w.id} onTakeOver={() => takeOver(w.id)} />
          ))}
        </div>
      )}

      {archived.length > 0 && (
        <>
          <h2 className="mt-10 text-sm font-semibold uppercase tracking-wide text-muted">Archived</h2>
          <div className="mt-3 grid grid-cols-2 gap-4 opacity-75">
            {archived.map((w) => (
              <WorkspaceCard key={w.id} workspace={w} busy={false} onTakeOver={() => undefined} />
            ))}
          </div>
        </>
      )}
    </AppShell>
  );
}

function WorkspaceCard({ workspace: w, busy, onTakeOver }: { workspace: WorkspaceSummary; busy: boolean; onTakeOver: () => void }) {
  return (
    <Card className="flex flex-col p-5">
      <div className="flex items-start justify-between gap-3">
        <Link href={`/workspaces/${w.id}`} className="text-lg font-semibold hover:text-brand">
          {w.name}
        </Link>
        {w.my_role && <RoleBadge role={w.my_role} />}
      </div>
      {w.description && <p className="mt-1 text-sm text-muted">{w.description}</p>}
      <p className="mt-4 text-sm text-muted">
        {w.links} {w.links === 1 ? "link" : "links"} · {w.people} {w.people === 1 ? "person" : "people"} ·{" "}
        {w.coordinators.length > 0 ? `Coordinator: ${w.coordinators.join(", ")}` : "No coordinator"}
        {w.archived_at && ` · archived ${formatDate(w.archived_at)}`}
      </p>
      <div className="mt-4 flex gap-4 text-sm">
        <Link href={`/links?workspace=${w.id}`} className="font-semibold text-brand hover:underline">
          Links →
        </Link>
        {w.can_manage ? (
          <Link href={`/workspaces/${w.id}`} className="font-semibold text-brand hover:underline">
            Manage people →
          </Link>
        ) : (
          <Link href={`/workspaces/${w.id}`} className="font-semibold text-brand hover:underline">
            Open →
          </Link>
        )}
        {w.can_take_over && (
          <Button variant="secondary" className="ml-auto !py-1.5" loading={busy} onClick={onTakeOver}>
            Take over
          </Button>
        )}
      </div>
    </Card>
  );
}
