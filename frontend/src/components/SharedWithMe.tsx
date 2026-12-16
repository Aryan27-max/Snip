"use client";

// "Shared with me" (PRD FR-S5): single links shared with you (Option B), who shared them, when access ends,
// and their clicks in the last 30 days. Each opens to the link and its stats, read-only.
//   GET /links/shared       · Export: GET /links/shared.csv
// An ended share, or a link moved to Trash, drops off this list by itself.

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { bare, fileUrl, formatCount, type SharedWithMe as Row } from "@/lib/links";
import { rolesFor } from "@/lib/permissions";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { AppShell } from "./AppShell";
import { Alert, Card, PageLoading } from "./ui";

export function SharedWithMe() {
  const session = useSession({ roles: rolesFor("see_links") });
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!session) return;
    api<{ shares: Row[] }>("/links/shared", { auth: true })
      .then((d) => setRows(d.shares))
      .catch((e: ApiError) => setError(e.message));
  }, [session]);

  if (!session) return <PageLoading />;
  return (
    <AppShell session={session} variant="member">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Shared with me</h1>
          <p className="mt-1 text-sm text-muted">Single links people shared with you from workspaces you&apos;re not in.</p>
        </div>
        <a href={fileUrl("/links/shared.csv")} download className="rounded-lg border border-line bg-white px-3 py-2 text-sm font-semibold hover:bg-gray-50">
          Export CSV
        </a>
      </div>
      <div className="mt-6">
        <Alert tone="info">You see stats for these links only. The rest of their workspace stays private. Access ends on the date shown.</Alert>
      </div>
      {error && (
        <div className="mt-4">
          <Alert>{error}</Alert>
        </div>
      )}
      <Card className="mt-6 overflow-x-auto">
        <table className="w-full min-w-[760px] table-fixed text-sm">
          <thead className="bg-gray-50 text-left text-xs uppercase tracking-wide text-muted">
            <tr>
              <th className="w-[20%] px-4 py-2.5">Short link</th>
              <th className="px-4 py-2.5">Title</th>
              <th className="w-[15%] px-4 py-2.5">Workspace</th>
              <th className="w-[17%] px-4 py-2.5">Shared by</th>
              <th className="w-[13%] px-4 py-2.5">Access</th>
              <th className="w-[120px] whitespace-nowrap px-4 py-2.5 text-right">Clicks · 30d</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {rows === null && !error && (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-muted">
                  Loading…
                </td>
              </tr>
            )}
            {rows?.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-muted">
                  Nothing is shared with you right now.
                </td>
              </tr>
            )}
            {rows?.map((row) => (
              <tr key={row.link.id}>
                <td className="break-all px-4 py-3 font-mono text-[13px]">
                  <Link href={`/links/${row.link.id}`} className="font-semibold text-brand hover:underline">
                    {bare(row.link.short_url)}
                  </Link>
                </td>
                <td className="px-4 py-3">
                  <p className="truncate font-semibold">{row.link.title ?? <span className="font-normal italic text-muted">No title</span>}</p>
                  <p className="truncate text-xs text-muted" title={row.link.destination}>
                    {bare(row.link.destination)}
                  </p>
                </td>
                <td className="truncate px-4 py-3 text-xs text-muted">{row.link.workspace ?? "—"}</td>
                <td className="px-4 py-3 text-xs">
                  {row.shared_by ?? "—"} <span className="text-muted">· {formatDate(row.shared_at)}</span>
                </td>
                <td className="px-4 py-3 text-xs">until {formatDate(row.expires_at)}</td>
                <td className="px-4 py-3 text-right tabular-nums">{formatCount(row.clicks_30d)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </AppShell>
  );
}
