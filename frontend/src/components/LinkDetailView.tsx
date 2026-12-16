"use client";

// One link (PRD FR-L3, FR-L5, FR-L6): where it goes, who owns it, who can see it, and its history.
//   GET    /links/{id}            load
//   PATCH  /links/{id}            destination, title, tags (the short code never changes)
//   POST   /links/{id}/owner      a coordinator hands it to someone else in the workspace
//   DELETE /links/{id} · POST /links/{id}/restore
// Phase 10: click stats and CSV (LinkStats), sharing with a Viewer (LinkSharing), and the per-link limit
// alert for the workspace's coordinators. Phase 11: the QR code and "Test the redirect" (LinkQr).

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { bare, daysLeft, destinationProblem, parseTags, TITLE_MAX, type LinkDetail, type LinkEvent } from "@/lib/links";
import { rolesFor } from "@/lib/permissions";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import type { Workspace } from "@/lib/workspaces";
import { AppShell } from "./AppShell";
import { CopyValue } from "./CopyValue";
import { LinkQr, RedirectTest } from "./LinkQr";
import { LinkSharing } from "./LinkSharing";
import { LinkStats } from "./LinkStats";
import { Alert, Button, ButtonLink, Card, Field, PageLoading, RoleBadge } from "./ui";

export function LinkDetailView() {
  const session = useSession({ roles: rolesFor("see_links") });
  const { id } = useParams<{ id: string }>();
  const [link, setLink] = useState<LinkDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [destination, setDestination] = useState("");
  const [title, setTitle] = useState("");
  const [tags, setTags] = useState("");
  const [owners, setOwners] = useState<{ user_id: number; full_name: string }[] | null>(null);
  const [newOwner, setNewOwner] = useState("");

  const reload = useCallback(() => {
    api<LinkDetail>(`/links/${id}`, { auth: true })
      .then(setLink)
      .catch((e: ApiError) => setLoadError(e.message));
  }, [id]);

  useEffect(() => {
    if (session) reload();
  }, [session, reload]);

  // Who it could be handed to: active coordinators and members of its workspace.
  useEffect(() => {
    if (!link?.can_change_owner || owners) return;
    api<Workspace>(`/workspaces/${link.workspace.id}`, { auth: true })
      .then((w) => setOwners(w.members.filter((m) => m.status === "active" && m.role !== "viewer" && m.user_id !== link.owner.id)))
      .catch(() => setOwners([]));
  }, [link, owners]);

  async function run(key: string, path: string, method: "POST" | "PATCH" | "DELETE", body: unknown, done: string) {
    setBusy(key);
    setNotice(null);
    try {
      setLink(await api<LinkDetail>(path, { method, auth: true, body }));
      setNotice({ tone: "success", text: done });
      return true;
    } catch (e) {
      setNotice({ tone: "error", text: (e as ApiError).message });
      return false;
    } finally {
      setBusy(null);
    }
  }

  if (!session) return <PageLoading />;
  const base = `/links/${id}`;

  return (
    <AppShell session={session} variant="member">
      <ButtonLink
        href={link?.access === "share" ? "/shared" : link ? `/links?workspace=${link.workspace.id}` : "/links"}
        variant="secondary"
        className="!px-3 !py-1.5"
      >
        {link?.access === "share" ? "← Shared with me" : "← Links"}
      </ButtonLink>
      {loadError && (
        <div className="mt-6">
          <Alert>{loadError}</Alert>
        </div>
      )}
      {!link && !loadError && <p className="mt-8 text-sm text-muted">Loading…</p>}

      {link && (
        <>
          <div className="mt-4 flex items-start justify-between gap-4">
            <div className="min-w-0">
              <h1 className="text-3xl font-bold">{link.title ?? bare(link.short_url)}</h1>
              <p className="mt-1 break-all text-sm text-muted">
                <span className="font-mono font-semibold text-brand">{bare(link.short_url)}</span> → {bare(link.destination)} · owner{" "}
                {link.owner.you ? "you" : link.owner.full_name}
                {link.owner.status === "disabled" && " (disabled)"} · {link.workspace.name}
              </p>
            </div>
            <div className="flex shrink-0 gap-2">
              {link.can_edit && !editing && (
                <>
                  <Button
                    variant="secondary"
                    onClick={() => {
                      setDestination(link.destination);
                      setTitle(link.title ?? "");
                      setTags(link.tags.join(", "));
                      setEditing(true);
                    }}
                  >
                    Edit
                  </Button>
                  <Button
                    variant="danger"
                    loading={busy === "trash"}
                    onClick={() => {
                      if (confirm("Move this link to Trash? It stops working at once. You can restore it for 30 days."))
                        run("trash", base, "DELETE", undefined, "Moved to Trash. It no longer redirects.");
                    }}
                  >
                    Delete
                  </Button>
                </>
              )}
              {link.can_restore && (
                <Button loading={busy === "restore"} onClick={() => run("restore", `${base}/restore`, "POST", undefined, "Restored. It redirects again.")}>
                  Restore
                </Button>
              )}
            </div>
          </div>

          {link.deleted_at && (
            <div className="mt-4">
              <Alert tone="warning">
                In Trash since {formatDate(link.deleted_at)} (by {link.deleted_by ?? "someone"}). It doesn&apos;t redirect, and it&apos;s erased in{" "}
                {daysLeft(link.erase_at)} days unless restored.
              </Alert>
            </div>
          )}
          {link.my_role === "coordinator" && !link.owner.you && link.can_edit && (
            <p className="mt-3 text-sm text-muted">
              You&apos;re a coordinator, so you can edit this link even though {link.owner.full_name} owns it. Every change is logged with your name.
            </p>
          )}
          {link.alerts.length > 0 && (
            <div className="mt-4">
              <Alert tone="warning">
                This link went over its limit of {link.alerts[0].limit.toLocaleString("en-IN")} clicks a minute at{" "}
                {new Date(link.alerts[0].at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}
                {link.alerts.length > 1 && ` (${link.alerts.length} times in the last day)`}. Until each such minute ended, visitors were
                turned away with &quot;too many requests&quot;. A campaign doing very well, or someone hammering the link.
              </Alert>
            </div>
          )}
          {notice && (
            <div className="mt-4">
              <Alert tone={notice.tone}>{notice.text}</Alert>
            </div>
          )}

          <div className="mt-6 grid grid-cols-[1fr_320px] gap-6">
            <div className="space-y-6">
              {editing ? (
                <Card className="p-6">
                  <form
                    className="space-y-4"
                    onSubmit={async (e) => {
                      e.preventDefault();
                      const body = { destination, title, tags: parseTags(tags) };
                      if (await run("edit", base, "PATCH", body, "Saved. The very next click goes to the new destination.")) setEditing(false);
                    }}
                  >
                    <Field
                      label="Destination URL"
                      name="destination"
                      value={destination}
                      onChange={(e) => setDestination(e.target.value)}
                      required
                      hint={destinationProblem(destination) ?? "The short link stays the same; only where it goes changes."}
                    />
                    <Field label="Title" name="title" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={TITLE_MAX} />
                    <Field label="Tags" name="tags" value={tags} onChange={(e) => setTags(e.target.value)} hint="Comma separated" />
                    <div className="flex gap-2">
                      <Button type="submit" loading={busy === "edit"} disabled={!!destinationProblem(destination)}>
                        Save
                      </Button>
                      <Button type="button" variant="secondary" onClick={() => setEditing(false)}>
                        Cancel
                      </Button>
                    </div>
                  </form>
                </Card>
              ) : (
                <Card className="space-y-4 p-6">
                  <div>
                    <CopyValue label="Short link" value={link.short_url} />
                    {!link.deleted_at && (
                      // Served by the API itself (the public redirect), not by this app. Opening it counts as a
                      // click; the preview (the short link with + at the end) shows where it goes and isn't counted.
                      <p className="mt-1.5 flex gap-4 text-xs">
                        <a href={link.short_url} target="_blank" rel="noopener noreferrer" className="font-semibold text-brand hover:underline">
                          Open ↗ <span className="font-normal text-muted">(counts as a click)</span>
                        </a>
                        <a href={`${link.short_url}+`} target="_blank" rel="noopener noreferrer" className="font-semibold text-brand hover:underline">
                          Preview ↗
                        </a>
                      </p>
                    )}
                  </div>
                  <div>
                    <p className="mb-1 text-sm font-semibold">Destination</p>
                    <a href={link.destination} target="_blank" rel="noopener noreferrer" className="break-all text-sm text-brand hover:underline">
                      {link.destination}
                    </a>
                  </div>
                  <dl className="grid grid-cols-2 gap-3 text-sm">
                    <div>
                      <dt className="text-muted">Created</dt>
                      <dd>{formatDate(link.created_at)}</dd>
                    </div>
                    <div>
                      <dt className="text-muted">Last edited</dt>
                      <dd>{link.updated_at ? `${formatDate(link.updated_at)} · ${link.updated_by ?? ""}` : "never"}</dd>
                    </div>
                    <div>
                      <dt className="text-muted">Tags</dt>
                      <dd>{link.tags.length ? link.tags.map((t) => `#${t}`).join(" ") : "none"}</dd>
                    </div>
                    <div>
                      <dt className="text-muted">Your role here</dt>
                      <dd>
                        {link.my_role ? (
                          <RoleBadge role={link.my_role} />
                        ) : link.access === "share" ? (
                          "shared with you (view only)"
                        ) : (
                          "not in this workspace (view only)"
                        )}
                      </dd>
                    </div>
                  </dl>
                </Card>
              )}

              <LinkStats linkId={link.id} code={link.code} />

              <RedirectTest link={link} />

              <Card className="p-6">
                <h2 className="font-semibold">Activity</h2>
                {link.history_visible && link.history.length === 0 ? (
                  <p className="mt-2 text-sm text-muted">Nothing recorded yet.</p>
                ) : link.history_visible ? (
                  <ol className="mt-3 space-y-3">
                    {link.history.map((event, i) => (
                      <li key={i} className="grid grid-cols-[120px_1fr] gap-3 text-sm">
                        <span className="text-muted">{formatDate(event.at)}</span>
                        <span>
                          <b>{event.by ?? "Someone"}</b> {describe(event)}
                        </span>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="mt-2 text-sm text-muted">Activity history is visible to the link&apos;s owner and coordinators.</p>
                )}
              </Card>
            </div>

            <div className="space-y-6">
              <LinkSharing link={link} onChanged={reload} />

              <LinkQr link={link} />

              {link.can_change_owner && (
                <Card className="p-5">
                  <h2 className="font-semibold">Change owner</h2>
                  <p className="mt-1 text-sm text-muted">Hand this link to an active coordinator or member of {link.workspace.name}.</p>
                  <div className="mt-3 flex gap-2">
                    <select
                      aria-label="New owner"
                      value={newOwner}
                      onChange={(e) => setNewOwner(e.target.value)}
                      className="min-w-0 flex-1 rounded-lg border border-line bg-white px-2 py-2 text-sm"
                    >
                      <option value="">Choose someone…</option>
                      {owners?.map((o) => (
                        <option key={o.user_id} value={o.user_id}>
                          {o.full_name}
                        </option>
                      ))}
                    </select>
                    <Button
                      variant="secondary"
                      disabled={!newOwner}
                      loading={busy === "owner"}
                      onClick={async () => {
                        const name = owners?.find((o) => o.user_id === Number(newOwner))?.full_name;
                        if (await run("owner", `${base}/owner`, "POST", { user_id: Number(newOwner) }, `${name} owns this link now.`)) {
                          setNewOwner("");
                          setOwners(null);
                        }
                      }}
                    >
                      Change
                    </Button>
                  </div>
                </Card>
              )}
            </div>
          </div>
        </>
      )}
    </AppShell>
  );
}

function describe(event: LinkEvent): string {
  const detail = event.detail as Record<string, [unknown, unknown]>;
  switch (event.action) {
    case "created":
      return "created the link";
    case "trashed":
      return "moved it to Trash";
    case "restored":
      return "restored it";
    case "shared":
      return `shared it with ${detail.with} until ${formatDate(String(detail.until))}`;
    case "unshared":
      return `stopped sharing it with ${detail.with}`;
    case "owner_changed":
      return `gave it to ${detail.owner?.[1]} (was ${detail.owner?.[0]})`;
    case "edited":
      return Object.entries(detail)
        .map(([field, [before, after]]) =>
          field === "destination"
            ? `changed the destination ${bare(String(before))} → ${bare(String(after))}`
            : field === "tags"
              ? `changed tags to ${(after as string[]).map((t) => `#${t}`).join(" ") || "none"}`
              : `changed the title to "${after ?? ""}"`,
        )
        .join("; ");
  }
}
