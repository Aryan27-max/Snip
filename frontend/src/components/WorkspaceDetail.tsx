"use client";

// One workspace and its people (PRD FR-W1, FR-W2). Everyone in it can look; its coordinators can change it.
//   GET    /workspaces/{id}                     load
//   PATCH  /workspaces/{id}                     name, description
//   POST   /workspaces/{id}/archive · /restore
//   POST   /workspaces/{id}/members             add someone      · PATCH / DELETE .../members/{user_id}
// Every change answers with the whole workspace again, which replaces what's shown.

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { rolesFor } from "@/lib/permissions";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { DESCRIPTION_MAX, NAME_MAX, type Person, type Workspace, type WorkspaceRole } from "@/lib/workspaces";
import { AppShell } from "./AppShell";
import { PeoplePicker, type Picked } from "./PeoplePicker";
import { Alert, Button, ButtonLink, Card, Field, PageLoading, RoleBadge, StatusBadge } from "./ui";

type Notice = { tone: "success" | "error"; text: string };

export function WorkspaceDetail() {
  const session = useSession({ roles: rolesFor("see_workspaces") });
  const { id } = useParams<{ id: string }>();
  const base = `/workspaces/${id}`;
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [people, setPeople] = useState<Person[] | null>(null);
  const [picked, setPicked] = useState<Picked>({});

  useEffect(() => {
    if (!session) return;
    api<Workspace>(base, { auth: true })
      .then(setWorkspace)
      .catch((e: ApiError) => setLoadError(e.message));
  }, [session, base]);

  const manage = !!workspace?.can_manage && !workspace.archived_at;

  // The add-people list is only for its coordinators.
  useEffect(() => {
    if (!manage || people) return;
    api<{ people: Person[] }>("/workspaces/people", { auth: true })
      .then((data) => setPeople(data.people))
      .catch(() => setPeople([]));
  }, [manage, people]);

  /** Runs one change and keeps the workspace the backend sends back. */
  const run = useCallback(
    async (key: string, path: string, method: "POST" | "PATCH" | "DELETE", body: unknown, done: string) => {
      setBusy(key);
      setNotice(null);
      try {
        setWorkspace(await api<Workspace>(path, { method, auth: true, body }));
        setNotice({ tone: "success", text: done });
        return true;
      } catch (e) {
        setNotice({ tone: "error", text: (e as ApiError).message });
        return false;
      } finally {
        setBusy(null);
      }
    },
    [],
  );

  async function addPicked() {
    for (const [userId, role] of Object.entries(picked)) {
      const person = people?.find((p) => p.user_id === Number(userId));
      const ok = await run("add", `${base}/members`, "POST", { user_id: Number(userId), role }, `${person?.full_name ?? "They"} can now see this workspace.`);
      if (!ok) return; // stop at the first refusal; its message is on screen
    }
    setPicked({});
  }

  if (!session) return <PageLoading />;

  return (
    <AppShell session={session} variant="member">
      <ButtonLink href="/workspaces" variant="secondary" className="!px-3 !py-1.5">
        ← Workspaces
      </ButtonLink>

      {loadError && (
        <div className="mt-6">
          <Alert>{loadError}</Alert>
        </div>
      )}
      {!workspace && !loadError && <p className="mt-8 text-sm text-muted">Loading…</p>}

      {workspace && (
        <>
          <div className="mt-4 flex items-start justify-between gap-4">
            {editing ? (
              <form
                className="flex-1 space-y-3"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (await run("edit", base, "PATCH", { name, description }, "Saved.")) setEditing(false);
                }}
              >
                <Field label="Name" name="name" value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX} required />
                <Field label="Description" name="description" value={description} onChange={(e) => setDescription(e.target.value)} maxLength={DESCRIPTION_MAX} />
                <div className="flex gap-2">
                  <Button type="submit" loading={busy === "edit"}>
                    Save
                  </Button>
                  <Button type="button" variant="secondary" onClick={() => setEditing(false)}>
                    Cancel
                  </Button>
                </div>
              </form>
            ) : (
              <div>
                <h1 className="text-3xl font-bold">
                  {workspace.name}{" "}
                  {workspace.archived_at && <span className="align-middle text-sm font-semibold text-muted">· Archived {formatDate(workspace.archived_at)}</span>}
                </h1>
                {workspace.description && <p className="mt-1 text-sm text-muted">{workspace.description}</p>}
                <p className="mt-2 text-sm text-muted">
                  {workspace.my_role ? (
                    <>
                      Your role here: <RoleBadge role={workspace.my_role} />
                    </>
                  ) : (
                    "You're not in this workspace. As a coordinator you can see it, but only its own coordinators change it."
                  )}
                </p>
              </div>
            )}
            {workspace.can_manage && !editing && (
              <div className="flex shrink-0 gap-2">
                {manage && (
                  <Button
                    variant="secondary"
                    onClick={() => {
                      setName(workspace.name);
                      setDescription(workspace.description ?? "");
                      setEditing(true);
                    }}
                  >
                    Edit
                  </Button>
                )}
                {workspace.archived_at ? (
                  <Button loading={busy === "restore"} onClick={() => run("restore", `${base}/restore`, "POST", undefined, "Restored. It's live again.")}>
                    Restore
                  </Button>
                ) : (
                  <Button
                    variant="danger"
                    loading={busy === "archive"}
                    onClick={() => {
                      if (confirm(`Archive "${workspace.name}"? It becomes read-only until you restore it.`))
                        run("archive", `${base}/archive`, "POST", undefined, "Archived. Nothing here can change until it's restored.");
                    }}
                  >
                    Archive
                  </Button>
                )}
              </div>
            )}
          </div>

          {notice && (
            <div className="mt-4">
              <Alert tone={notice.tone}>{notice.text}</Alert>
            </div>
          )}

          <Card className="mt-6 overflow-hidden">
            <div className="border-b border-line px-5 py-4">
              <h2 className="font-semibold">People in {workspace.name}</h2>
              <p className="text-sm text-muted">Members and Viewers here see every link in this workspace.</p>
            </div>
            <table className="w-full text-sm">
              <thead className="bg-gray-50 text-left text-xs uppercase tracking-wide text-muted">
                <tr>
                  <th className="px-5 py-2.5">Person</th>
                  <th className="px-5 py-2.5">Role here</th>
                  <th className="px-5 py-2.5">Status</th>
                  <th className="px-5 py-2.5">Added</th>
                  {manage && <th className="px-5 py-2.5" />}
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {workspace.members.map((m) => (
                  <tr key={m.user_id}>
                    <td className="px-5 py-3">
                      <p className="font-semibold">
                        {m.full_name} {m.you && <span className="font-normal text-muted">(you)</span>}
                      </p>
                      <p className="text-xs text-muted">{m.email}</p>
                    </td>
                    <td className="px-5 py-3">
                      {manage && m.role_choices.length > 1 ? (
                        <select
                          value={m.role}
                          disabled={busy === `role-${m.user_id}`}
                          onChange={(e) =>
                            run(`role-${m.user_id}`, `${base}/members/${m.user_id}`, "PATCH", { role: e.target.value as WorkspaceRole }, `${m.full_name} is now a ${e.target.value} here.`)
                          }
                          aria-label={`Role of ${m.full_name} here`}
                          className="rounded-lg border border-line bg-white px-2 py-1.5 text-sm capitalize"
                        >
                          {m.role_choices.map((choice) => (
                            <option key={choice} value={choice}>
                              {choice}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <RoleBadge role={m.role} />
                      )}
                    </td>
                    <td className="px-5 py-3">
                      <StatusBadge status={m.status} />
                    </td>
                    <td className="px-5 py-3 text-xs text-muted">
                      {formatDate(m.added_at)}
                      {m.added_by && ` · by ${m.added_by}`}
                    </td>
                    {manage && (
                      <td className="px-5 py-3 text-right">
                        {m.role === "coordinator" ? (
                          <span className="text-xs text-muted" title="An admin changes this by changing their company role">
                            Can&apos;t remove
                          </span>
                        ) : (
                          <Button
                            variant="danger"
                            className="!px-3 !py-1.5"
                            loading={busy === `remove-${m.user_id}`}
                            onClick={() => run(`remove-${m.user_id}`, `${base}/members/${m.user_id}`, "DELETE", undefined, `${m.full_name} was removed from this workspace.`)}
                          >
                            Remove
                          </Button>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>

          {manage && (
            <Card className="mt-6 p-6">
              <h2 className="font-semibold">Add people</h2>
              <p className="mb-3 mt-1 text-sm text-muted">Choose who is in this workspace, and whether they&apos;re a Member or Viewer inside it.</p>
              {people ? (
                <PeoplePicker people={people} picked={picked} onChange={setPicked} exclude={workspace.members.map((m) => m.user_id)} />
              ) : (
                <p className="text-sm text-muted">Loading…</p>
              )}
              <div className="mt-4 flex justify-end">
                <Button loading={busy === "add"} disabled={Object.keys(picked).length === 0} onClick={addPicked}>
                  Add {Object.keys(picked).length || ""} to workspace
                </Button>
              </div>
            </Card>
          )}
        </>
      )}
    </AppShell>
  );
}
