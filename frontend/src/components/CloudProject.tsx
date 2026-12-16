"use client";

// Snip Cloud: one project. Shows and changes its client ID/secret, redirect addresses and members.
//   GET    /cloud/projects/{id}                     load
//   POST   /cloud/projects/{id}/secret              new secret (shown once)
//   POST   /cloud/projects/{id}/redirect-uris       add an address     · DELETE .../redirect-uris/{n}
//   POST   /cloud/projects/{id}/members             allow someone in   · DELETE .../members/{n}
//   DELETE /cloud/projects/{id}                     delete the project

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { redirectUriProblem, type Project, type ProjectTag } from "@/lib/cloud";
import { formatDate } from "@/lib/rules";
import { useSession } from "@/lib/useSession";
import { rolesFor } from "@/lib/permissions";
import { AppShell } from "./AppShell";
import { CopyValue } from "./CopyValue";
import { Alert, Button, Card, Field, PageLoading } from "./ui";

// Where a message shows: next to the section whose button made it, so it's on screen.
type Where = "top" | "uris" | "members";
type Notice = { tone: "success" | "error"; text: string; where: Where };

function whereOf(key: string): Where {
  if (key.startsWith("uri")) return "uris";
  if (key.startsWith("m-")) return "members";
  return "top";
}

export function CloudProject() {
  const session = useSession({ roles: rolesFor("use_snip_cloud") });
  const { clientId } = useParams<{ clientId: string }>();
  const router = useRouter();
  const [project, setProject] = useState<Project | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState<string | null>(null); // which button is working
  const [secret, setSecret] = useState<string | null>(null); // a new secret, shown once
  const [newUri, setNewUri] = useState("");
  const [newEmail, setNewEmail] = useState("");
  const [newTag, setNewTag] = useState<ProjectTag>("viewer");

  const base = `/cloud/projects/${clientId}`;

  useEffect(() => {
    if (!session) return;
    api<{ project: Project }>(base, { auth: true })
      .then((data) => setProject(data.project))
      .catch((e: ApiError) => setLoadError(e.message));
  }, [session, base]);

  /** Runs one change, shows its message, and keeps the project the backend sends back. */
  async function run(key: string, path: string, method: "POST" | "DELETE", body?: unknown, after?: () => void) {
    setBusy(key);
    setNotice(null);
    try {
      const result = await api<{ message: string; project?: Project }>(path, { method, auth: true, body });
      if (result.project) setProject(result.project);
      setNotice({ tone: "success", text: result.message, where: whereOf(key) });
      after?.();
    } catch (e) {
      setNotice({ tone: "error", text: (e as ApiError).message, where: whereOf(key) });
    } finally {
      setBusy(null);
    }
  }

  async function makeSecret() {
    if (!confirm("Make a new client secret? The current one stops working straight away, so your app can't sign anyone in until you update it.")) return;
    setBusy("secret");
    setNotice(null);
    try {
      const result = await api<{ message: string; client_secret: string }>(`${base}/secret`, { method: "POST", auth: true });
      setSecret(result.client_secret);
    } catch (e) {
      setNotice({ tone: "error", text: (e as ApiError).message, where: "top" });
    } finally {
      setBusy(null);
    }
  }

  async function deleteProject() {
    if (!project || !confirm(`Delete “${project.name}”? Its app can't sign anyone in with Snip again. This can't be undone.`)) return;
    setBusy("delete");
    try {
      await api(base, { method: "DELETE", auth: true });
      router.replace("/cloud");
    } catch (e) {
      setNotice({ tone: "error", text: (e as ApiError).message, where: "top" });
      setBusy(null);
    }
  }

  if (!session) return <PageLoading />;

  if (loadError || !project) {
    return (
      <AppShell session={session} variant="cloud">
        <Link href="/cloud" className="text-sm text-muted">
          ← Projects
        </Link>
        <div className="mt-6">{loadError ? <Alert>{loadError}</Alert> : <p className="text-sm text-muted">Loading…</p>}</div>
      </AppShell>
    );
  }

  const uriProblem = redirectUriProblem(newUri);
  const noticeAt = (where: Where) =>
    notice?.where === where && (
      <div className="mt-4">
        <Alert tone={notice.tone}>{notice.text}</Alert>
      </div>
    );

  return (
    <AppShell session={session} variant="cloud">
      <Link href="/cloud" className="text-sm text-muted">
        ← Projects
      </Link>
      <h1 className="mt-2 text-3xl font-bold">{project.name}</h1>
      <p className="mt-1 text-sm text-muted">
        Made {formatDate(project.created_at)}
        {project.created_by && ` by ${project.created_by}`}
      </p>

      {noticeAt("top")}

      {/* ---------- Credentials ---------- */}
      <Card className="mt-6 space-y-4 p-6">
        <h2 className="font-semibold">Credentials</h2>
        <CopyValue label="Client ID" value={project.client_id} />
        {secret ? (
          <>
            <CopyValue label="New client secret" value={secret} secret />
            <Alert tone="warning">The old secret has stopped working. Copy this one now and put it in your app&apos;s server settings: it won&apos;t be shown again.</Alert>
          </>
        ) : (
          <div>
            <p className="mb-1.5 text-sm font-semibold">Client secret</p>
            <div className="flex items-center justify-between gap-4 rounded-lg border border-line bg-gray-50 px-3 py-2 text-sm text-muted">
              <span>Hidden. Snip only keeps a scrambled copy.</span>
              <Button variant="secondary" className="!py-1.5" loading={busy === "secret"} onClick={makeSecret}>
                Make a new secret
              </Button>
            </div>
          </div>
        )}
      </Card>

      {/* ---------- Redirect addresses ---------- */}
      <Card className="mt-6 p-6">
        <h2 className="font-semibold">Redirect addresses</h2>
        <p className="mt-1 text-sm text-muted">Snip only sends people back to these, and the address must match exactly.</p>
        <ul className="mt-4 divide-y divide-line rounded-lg border border-line">
          {project.redirect_uris.map((u) => (
            <li key={u.id} className="flex items-center justify-between gap-4 px-4 py-2.5">
              <code className="break-all text-sm">{u.uri}</code>
              <Button
                variant="danger"
                className="!py-1"
                disabled={project.redirect_uris.length === 1}
                title={project.redirect_uris.length === 1 ? "A project needs at least one address" : undefined}
                loading={busy === `uri-${u.id}`}
                onClick={() => run(`uri-${u.id}`, `${base}/redirect-uris/${u.id}`, "DELETE")}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
        <form
          className="mt-4 flex items-start gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            run("uri-add", `${base}/redirect-uris`, "POST", { uri: newUri.trim() }, () => setNewUri(""));
          }}
        >
          <Field label="Add an address" name="new_uri" className="flex-1" value={newUri} onChange={(e) => setNewUri(e.target.value)} placeholder="https://xyz.com/login/snip" hint={uriProblem ?? undefined} required />
          <Button type="submit" className="mt-7" loading={busy === "uri-add"} disabled={!!uriProblem}>
            Add
          </Button>
        </form>
        {noticeAt("uris")}
      </Card>

      {/* ---------- Members ---------- */}
      <Card className="mt-6 p-6">
        <h2 className="font-semibold">Who may sign in</h2>
        <p className="mt-1 text-sm text-muted">Only these {session.user.company} people can use Login with Snip on this app. Their tag goes to the app as their role.</p>
        <ul className="mt-4 divide-y divide-line rounded-lg border border-line">
          {project.members.length === 0 && <li className="px-4 py-3 text-sm text-muted">No one yet: nobody can sign in to this app.</li>}
          {project.members.map((m) => (
            <li key={m.id} className="flex items-center justify-between gap-4 px-4 py-2.5">
              <div>
                <p className="text-sm font-semibold">
                  {m.full_name} <span className="ml-1 rounded-md border border-line px-2 py-0.5 text-xs font-semibold capitalize">{m.role}</span>
                </p>
                <p className="text-xs text-muted">{m.email}</p>
              </div>
              <Button variant="danger" className="!py-1" loading={busy === `m-${m.id}`} onClick={() => run(`m-${m.id}`, `${base}/members/${m.id}`, "DELETE")}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
        <form
          className="mt-4 flex items-start gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            run("m-add", `${base}/members`, "POST", { email: newEmail.trim(), role: newTag }, () => setNewEmail(""));
          }}
        >
          <Field label="Work email" name="new_email" type="email" className="flex-1" value={newEmail} onChange={(e) => setNewEmail(e.target.value)} placeholder={`name@${session.user.email.split("@")[1]}`} required />
          <div>
            <label htmlFor="new_tag" className="mb-1.5 block text-sm font-semibold">
              Tag
            </label>
            <select id="new_tag" value={newTag} onChange={(e) => setNewTag(e.target.value as ProjectTag)} className="rounded-lg border border-line bg-white px-3 py-2.5 text-sm">
              <option value="viewer">Viewer</option>
              <option value="admin">Admin</option>
            </select>
          </div>
          <Button type="submit" className="mt-7" loading={busy === "m-add"}>
            Add
          </Button>
        </form>
        {noticeAt("members")}
      </Card>

      {/* ---------- Danger zone ---------- */}
      <Card className="mt-6 flex items-center justify-between gap-4 border-red-200 p-6">
        <div>
          <h2 className="font-semibold text-red-700">Delete this project</h2>
          <p className="mt-1 text-sm text-muted">Its client ID and secret stop working, and its app can&apos;t sign anyone in.</p>
        </div>
        <Button variant="danger" loading={busy === "delete"} onClick={deleteProject}>
          Delete project
        </Button>
      </Card>
    </AppShell>
  );
}
