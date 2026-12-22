"use client";

// The Links page and the Trash page (PRD FR-L4, FR-L5). One component, two views:
//   /links?workspace=3   live links: create, search, filter by workspace / tag, tabs, sort
//   /trash?workspace=3   deleted links with Restore and "erased in N days"
// Everyone sees the links of their workspaces; the Edit/Delete buttons show only where the API would allow
// them (coordinators: any link in workspaces they coordinate; members: their own). Viewers see "View only".
//   GET    /links?...           the list and the tab counts
//   DELETE /links/{id}          to Trash     · POST /links/{id}/restore   back
//   GET    /workspaces          for the workspace filter and the create form
//   POST   /reports             "Export CSV": the list as a file (same workspace / tab / search / tag / order),
//                               made in the background and downloaded from Reports (Phase 21, FR-RP7)
//   GET    /links/alerts        coordinators: links that went over their per-minute limit in the last day

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { bare, daysLeft, formatCount, type LimitAlert, type LinkDetail, type LinkList, type LinkRow } from "@/lib/links";
import { can, rolesFor } from "@/lib/permissions";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import type { WorkspaceSummary } from "@/lib/workspaces";
import { AppShell } from "./AppShell";
import { ExportToReports } from "./ExportToReports";
import { NewLinkForm } from "./NewLinkForm";
import { Alert, Button, Card, PageLoading } from "./ui";

type Tab = "all" | "mine" | "owner_disabled";

export function LinksTable({ trash = false }: { trash?: boolean }) {
  const session = useSession({ roles: rolesFor("see_links") });
  const router = useRouter();
  const params = useSearchParams();
  const workspaceId = params.get("workspace") ? Number(params.get("workspace")) : null;

  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[] | null>(null);
  const [data, setData] = useState<LinkList | null>(null);
  const [tab, setTab] = useState<Tab>("all");
  const [q, setQ] = useState("");
  const [tag, setTag] = useState<string | null>(null);
  const [sort, setSort] = useState<"newest" | "oldest" | "title">("newest");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [fresh, setFresh] = useState<number | null>(null); // the link just made, highlighted
  const [alerts, setAlerts] = useState<LimitAlert[]>([]);

  // Coordinators: links of theirs that hit the per-minute limit lately (the API returns none to others).
  useEffect(() => {
    if (!session || trash || session.user.role !== "coordinator") return;
    api<{ alerts: LimitAlert[] }>("/links/alerts", { auth: true })
      .then((d) => setAlerts(d.alerts))
      .catch(() => setAlerts([]));
  }, [session, trash]);

  useEffect(() => {
    if (!session) return;
    api<{ workspaces: WorkspaceSummary[] }>("/workspaces", { auth: true })
      .then((d) => setWorkspaces(d.workspaces))
      .catch((e: ApiError) => setError(e.message));
  }, [session]);

  const load = useCallback(() => {
    const query = new URLSearchParams({ view: trash ? "trash" : tab, sort });
    if (workspaceId) query.set("workspace_id", String(workspaceId));
    if (q.trim()) query.set("q", q.trim());
    if (tag) query.set("tag", tag);
    api<LinkList>(`/links?${query}`, { auth: true })
      .then(setData)
      .catch((e: ApiError) => setError(e.message));
  }, [trash, tab, sort, workspaceId, q, tag]);

  useEffect(() => {
    if (!session) return;
    const timer = setTimeout(load, q ? 250 : 0); // wait for typing to pause before searching
    return () => clearTimeout(timer);
  }, [session, load, q]);

  const creatable = useMemo(
    () => (workspaces ?? []).filter((w) => !w.archived_at && (w.my_role === "coordinator" || w.my_role === "member")),
    [workspaces],
  );

  async function act(row: LinkRow, kind: "trash" | "restore") {
    if (kind === "trash" && !confirm(`Move ${bare(row.short_url)} to Trash? It stops working at once. You can restore it for ${data?.trash_days ?? 30} days.`)) return;
    setBusy(row.id);
    setError(null);
    setNotice(null);
    try {
      await api(`/links/${row.id}${kind === "restore" ? "/restore" : ""}`, { method: kind === "restore" ? "POST" : "DELETE", auth: true });
      setNotice(kind === "trash" ? `${bare(row.short_url)} moved to Trash.` : `${bare(row.short_url)} restored. It works again.`);
      load();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(null);
    }
  }

  function pickWorkspace(id: string) {
    router.replace(id ? `${trash ? "/trash" : "/links"}?workspace=${id}` : trash ? "/trash" : "/links");
  }

  if (!session) return <PageLoading />;
  const coordinator = can(session.user.role, "edit_any_link");
  const current = workspaces?.find((w) => w.id === workspaceId);
  const shortBase = data ? `${bare(data.short_base)}/` : "";

  return (
    <AppShell session={session} variant="member">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">{trash ? "Trash" : "Links"}</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">
            {trash
              ? `Deleted links stop redirecting at once and are erased automatically after ${data?.trash_days ?? 30} days. ` +
                (coordinator ? "You see everyone's deleted links in workspaces you coordinate." : "You see and restore your own.") +
                " Nobody can erase a link early, so a mistake can always be undone."
              : current
                ? `${current.name} · ${current.links} links · ${roleLine(current.my_role, coordinator)}`
                : `All your workspaces · ${
                    coordinator
                      ? "you can change any link in workspaces you coordinate"
                      : can(session.user.role, "create_link")
                        ? "you can edit and delete the links you created"
                        : "view only"
                  }`}
          </p>
        </div>
        <select
          aria-label="Workspace"
          value={workspaceId ?? ""}
          onChange={(e) => pickWorkspace(e.target.value)}
          className="rounded-lg border border-line bg-white px-3 py-2 text-sm"
        >
          <option value="">All workspaces</option>
          {workspaces?.map((w) => (
            <option key={w.id} value={w.id}>
              {w.name}
              {w.archived_at ? " (archived)" : ""}
            </option>
          ))}
        </select>
      </div>

      {!trash && session.user.role === "viewer" && (
        <div className="mt-6">
          <Alert tone="info">You have view access. You can browse, search and export. To create links, ask a coordinator of the workspace.</Alert>
        </div>
      )}

      {alerts.length > 0 && (
        <div className="mt-6">
          <Alert tone="warning">
            {[...new Map(alerts.map((a) => [a.link_id, a])).values()].map((a, i) => (
              <span key={a.link_id}>
                {i > 0 && " · "}
                <Link href={`/links/${a.link_id}`} className="font-semibold underline">
                  {bare(a.short_url)}
                </Link>
              </span>
            ))}{" "}
            went over the limit of {formatCount(alerts[0].limit)} clicks a minute in the last day. Visitors were turned away until each such minute
            ended.
          </Alert>
        </div>
      )}

      {!trash && data && can(session.user.role, "create_link") && (
        <NewLinkForm
          workspaces={creatable}
          workspaceId={workspaceId}
          shortBase={shortBase}
          onCreated={(link: LinkDetail) => {
            setFresh(link.id);
            setNotice(`Created ${bare(link.short_url)}.`);
            setTab("all");
            load();
          }}
        />
      )}

      {(error || notice) && (
        <div className="mt-4">
          <Alert tone={error ? "error" : "success"}>{error ?? notice}</Alert>
        </div>
      )}

      <div className="mt-6 flex flex-wrap items-center gap-2">
        {!trash && data && (
          <>
            <TabButton active={tab === "all"} onClick={() => setTab("all")}>
              All · {data.counts.all}
            </TabButton>
            {can(session.user.role, "create_link") && (
              <TabButton active={tab === "mine"} onClick={() => setTab("mine")}>
                {coordinator ? "Created by me" : "Mine"} · {data.counts.mine}
              </TabButton>
            )}
            {coordinator && (
              <TabButton active={tab === "owner_disabled"} onClick={() => setTab("owner_disabled")}>
                Owner disabled · {data.counts.owner_disabled}
              </TabButton>
            )}
            {can(session.user.role, "create_link") && (
              <Link href={workspaceId ? `/trash?workspace=${workspaceId}` : "/trash"} className="rounded-full px-3 py-1.5 text-sm text-muted hover:bg-gray-100">
                {coordinator ? "Trash" : "My trash"} · {data.counts.trash}
              </Link>
            )}
          </>
        )}
        {tag && (
          <button onClick={() => setTag(null)} className="rounded-full bg-brand-soft px-3 py-1.5 text-sm font-semibold text-brand">
            #{tag} ×
          </button>
        )}
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search code, title or destination"
          aria-label="Search links"
          className="ml-auto w-72 rounded-lg border border-line bg-white px-3 py-2 text-sm outline-none focus:border-brand"
        />
        {!trash && (
          <select aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value as typeof sort)} className="rounded-lg border border-line bg-white px-2 py-2 text-sm">
            <option value="newest">Newest first</option>
            <option value="oldest">Oldest first</option>
            <option value="title">Title A–Z</option>
          </select>
        )}
        {can(session.user.role, "make_reports") && (
          <ExportToReports
            request={{ kind: "links", workspace_id: workspaceId, filters: { view: trash ? "trash" : tab, q: q.trim(), tag, sort } }}
          />
        )}
      </div>

      <Card className="mt-3 overflow-x-auto">
        {/* Fixed column widths: long titles and destinations shorten with "…" instead of pushing columns off screen. */}
        <table className="w-full min-w-[760px] table-fixed text-sm">
          <thead className="bg-gray-50 text-left text-xs uppercase tracking-wide text-muted">
            <tr>
              <th className="w-[22%] px-4 py-2.5">Short link</th>
              <th className="px-4 py-2.5">Title &amp; destination</th>
              <th className="w-[15%] px-4 py-2.5">Owner</th>
              <th className="w-[15%] px-4 py-2.5">{trash ? "Deleted by" : workspaceId ? "Created" : "Workspace"}</th>
              {!trash && <th className="w-[120px] whitespace-nowrap px-4 py-2.5 text-right">Clicks · 30d</th>}
              <th className="w-[150px] px-4 py-2.5 text-right">{trash ? "Erased in" : ""}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {data === null && (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-muted">
                  Loading…
                </td>
              </tr>
            )}
            {data?.links.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-muted">
                  {trash ? "Trash is empty." : q || tag ? "No links match." : "No links here yet."}
                </td>
              </tr>
            )}
            {data?.links.map((row) => (
              <tr key={row.id} className={row.owner.you && !trash ? "bg-emerald-50/40" : row.id === fresh ? "bg-brand-soft" : ""}>
                <td className="break-all px-4 py-3 font-mono text-[13px]">
                  <Link href={`/links/${row.id}`} className="font-semibold text-brand hover:underline">
                    {bare(row.short_url)}
                  </Link>
                </td>
                <td className="px-4 py-3">
                  <p className="truncate font-semibold">{row.title ?? <span className="font-normal italic text-muted">No title</span>}</p>
                  <p className="truncate text-xs text-muted" title={row.destination}>
                    {bare(row.destination)}
                  </p>
                  {row.tags.length > 0 && (
                    <p className="mt-1 flex flex-wrap gap-1">
                      {row.tags.map((t) => (
                        <button key={t} onClick={() => setTag(t)} className="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-muted hover:bg-gray-200">
                          #{t}
                        </button>
                      ))}
                    </p>
                  )}
                </td>
                <td className="px-4 py-3">
                  {row.owner.full_name}
                  {row.owner.you && <span className="ml-1 text-xs font-semibold text-emerald-700">you</span>}
                  {row.owner.status === "disabled" && <span className="ml-1 rounded bg-gray-100 px-1.5 text-xs text-muted">disabled</span>}
                </td>
                <td className="px-4 py-3 text-xs text-muted">
                  {trash ? `${row.deleted_by ?? "—"} · ${formatDate(row.deleted_at)}` : workspaceId ? formatDate(row.created_at) : row.workspace.name}
                </td>
                {!trash && <td className="px-4 py-3 text-right tabular-nums">{formatCount(row.clicks_30d ?? 0)}</td>}
                <td className="whitespace-nowrap px-4 py-3 text-right">
                  {trash ? (
                    <span className="flex flex-col items-end gap-1.5">
                      <span className="text-xs text-muted">{daysLeft(row.erase_at)} days left</span>
                      {row.can_restore && (
                        <Button variant="secondary" className="!px-3 !py-1.5" loading={busy === row.id} onClick={() => act(row, "restore")}>
                          Restore
                        </Button>
                      )}
                    </span>
                  ) : row.can_edit ? (
                    <span className="flex justify-end gap-2">
                      <Link href={`/links/${row.id}`} className="rounded-lg border border-line px-3 py-1.5 text-xs font-semibold hover:bg-gray-50">
                        {row.owner.status === "disabled" && row.can_change_owner ? "Reassign" : "Edit"}
                      </Link>
                      <Button variant="danger" className="!px-3 !py-1.5 !text-xs" loading={busy === row.id} onClick={() => act(row, "trash")}>
                        Delete
                      </Button>
                    </span>
                  ) : (
                    can(session.user.role, "create_link") && <span className="text-xs text-muted">View only</span>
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

function roleLine(role: WorkspaceSummary["my_role"], coordinator: boolean): string {
  if (role === "coordinator") return "you can change any of them";
  if (role === "member") return "you can edit and delete the links you created";
  if (role === "viewer") return "view only";
  return coordinator ? "you're not in this workspace: view only" : "view only";
}

function TabButton({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button onClick={onClick} className={`rounded-full px-3 py-1.5 text-sm ${active ? "bg-navy font-semibold text-white" : "text-muted hover:bg-gray-100"}`}>
      {children}
    </button>
  );
}
