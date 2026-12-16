"use client";

// Snip Cloud: make a project, then show its client ID and client secret.
//   POST /cloud/projects { name, redirect_uri, member: { email, role } }
// The secret is shown ONCE, on this screen. Snip only keeps its hash.

import Link from "next/link";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { redirectUriProblem, TAG_INFO, type Project, type ProjectTag } from "@/lib/cloud";
import { useSession } from "@/lib/useSession";
import { rolesFor } from "@/lib/permissions";
import { AppShell } from "@/components/AppShell";
import { CopyValue } from "@/components/CopyValue";
import { Alert, Button, ButtonLink, Card, Field, PageLoading } from "@/components/ui";

const TAGS: ProjectTag[] = ["admin", "viewer"];

export default function NewProjectPage() {
  const session = useSession({ roles: rolesFor("use_snip_cloud") });
  const [name, setName] = useState("");
  const [redirectUri, setRedirectUri] = useState("");
  const [email, setEmail] = useState<string | null>(null); // null → not touched yet: use their own email
  const [tag, setTag] = useState<ProjectTag>("admin");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [made, setMade] = useState<{ client_secret: string; project: Project } | null>(null);

  if (!session) return <PageLoading />;
  const memberEmail = email ?? session.user.email;
  const domain = session.user.email.split("@")[1];
  const uriProblem = redirectUriProblem(redirectUri);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await api<{ client_secret: string; project: Project }>("/cloud/projects", {
        method: "POST",
        auth: true,
        body: { name: name.trim(), redirect_uri: redirectUri.trim(), member: { email: memberEmail.trim(), role: tag } },
      });
      setMade(result);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoading(false);
    }
  }

  // ---------- After: the credentials, shown once ----------
  if (made) {
    return (
      <AppShell session={session} variant="cloud">
        <Card className="mx-auto mt-6 max-w-2xl p-8">
          <div className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700">✓</div>
          <h1 className="mt-4 text-2xl font-bold">{made.project.name} is ready</h1>
          <p className="mt-1 text-sm text-muted">Put these two values in your app&apos;s server settings.</p>

          <div className="mt-6 space-y-4">
            <CopyValue label="Client ID" value={made.project.client_id} />
            <CopyValue label="Client secret" value={made.client_secret} secret />
          </div>
          <div className="mt-4">
            <Alert tone="warning">
              Copy the client secret now. Snip only keeps a scrambled copy, so it can&apos;t be shown again. If you lose it,
              make a new one on the project page. Keep it on your app&apos;s server, never in browser code.
            </Alert>
          </div>

          <div className="mt-6 flex gap-3">
            <ButtonLink href={`/cloud/projects/${made.project.client_id}`}>Open the project</ButtonLink>
            <ButtonLink href="/cloud" variant="secondary">
              All projects
            </ButtonLink>
          </div>
        </Card>
      </AppShell>
    );
  }

  // ---------- Before: the form ----------
  return (
    <AppShell session={session} variant="cloud">
      <Link href="/cloud" className="text-sm text-muted">
        ← Projects
      </Link>
      <h1 className="mt-2 text-3xl font-bold">New project</h1>
      <p className="mt-1 text-sm text-muted">One project per app that offers &quot;Login with Snip&quot;.</p>

      <div className="mt-6 grid grid-cols-[1fr_300px] gap-6">
        <form onSubmit={submit}>
          <Card className="space-y-8 p-6">
            <section>
              <h2 className="mb-4 font-semibold">1 · The app</h2>
              <div className="space-y-4">
                <Field label="Project name" name="name" value={name} onChange={(e) => setName(e.target.value)} hint="People see it when they sign in: “XYZ wants to know who you are”." required />
                <Field
                  label="Redirect address"
                  name="redirect_uri"
                  value={redirectUri}
                  onChange={(e) => setRedirectUri(e.target.value)}
                  placeholder="http://localhost:3002/login/snip"
                  hint={uriProblem ?? "Where Snip sends people back after they sign in. It must match exactly. You can add more later."}
                  required
                />
              </div>
            </section>

            <section>
              <h2 className="mb-4 font-semibold">2 · Who may sign in</h2>
              <Field
                label="Snip email"
                name="email"
                type="email"
                value={memberEmail}
                onChange={(e) => setEmail(e.target.value)}
                hint={`The first person allowed in: an active ${session.user.company} account (…@${domain}). Add more people later.`}
                required
              />
              <div className="mt-4 grid grid-cols-2 gap-3" role="radiogroup">
                {TAGS.map((t) => (
                  <button
                    key={t}
                    type="button"
                    role="radio"
                    aria-checked={tag === t}
                    onClick={() => setTag(t)}
                    className={`rounded-xl border p-4 text-left ${tag === t ? "border-brand bg-brand-soft ring-2 ring-brand/20" : "border-line bg-white"}`}
                  >
                    <p className="font-semibold capitalize">{t}</p>
                    <p className="mt-1 text-xs text-muted">{TAG_INFO[t]}</p>
                  </button>
                ))}
              </div>
            </section>

            {error && <Alert>{error}</Alert>}
            <div className="flex justify-end gap-3">
              <ButtonLink href="/cloud" variant="secondary">
                Cancel
              </ButtonLink>
              <Button type="submit" loading={loading} disabled={!!uriProblem}>
                Create project
              </Button>
            </div>
          </Card>
        </form>

        <Card className="h-fit p-5 text-sm">
          <h2 className="font-semibold">What you get</h2>
          <ul className="mt-3 space-y-2 text-muted">
            <li>
              <b className="text-ink">Client ID</b>: public. It goes in the sign-in link to Snip.
            </li>
            <li>
              <b className="text-ink">Client secret</b>: private. Your app&apos;s server sends it when it swaps the
              one-time code for an ID token. Shown once.
            </li>
          </ul>
          <p className="mt-4 text-xs text-muted">Only people on the project&apos;s list can sign in to the app, with the tag you give them.</p>
        </Card>
      </div>
    </AppShell>
  );
}
