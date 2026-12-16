"use client";

// New workspace (PRD FR-W1): name, description and the first people. Coordinators only.
//   GET  /workspaces/people   who can be picked
//   POST /workspaces          {name, description, members: [{user_id, role}]}  → you become its coordinator

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { api, ApiError } from "@/lib/api";
import { rolesFor } from "@/lib/permissions";
import { useSession } from "@/lib/useSession";
import { DESCRIPTION_MAX, NAME_MAX, WORKSPACE_ROLE_INFO, type Person, type Workspace, type WorkspaceRole } from "@/lib/workspaces";
import { AppShell } from "@/components/AppShell";
import { PeoplePicker, type Picked } from "@/components/PeoplePicker";
import { Alert, Button, ButtonLink, Card, Field, PageLoading } from "@/components/ui";

export default function NewWorkspacePage() {
  const session = useSession({ roles: rolesFor("create_workspace") });
  const router = useRouter();
  const [people, setPeople] = useState<Person[] | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [picked, setPicked] = useState<Picked>({});
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!session) return;
    api<{ people: Person[] }>("/workspaces/people", { auth: true })
      .then((data) => setPeople(data.people))
      .catch((e: ApiError) => setError(e.message));
  }, [session]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const members = Object.entries(picked).map(([user_id, role]) => ({ user_id: Number(user_id), role }));
      const workspace = await api<Workspace>("/workspaces", { method: "POST", auth: true, body: { name, description, members } });
      router.replace(`/workspaces/${workspace.id}`);
    } catch (e) {
      setError((e as ApiError).message);
      setSaving(false);
    }
  }

  if (!session) return <PageLoading />;

  return (
    <AppShell session={session} variant="member">
      <ButtonLink href="/workspaces" variant="secondary" className="!px-3 !py-1.5">
        ← Workspaces
      </ButtonLink>
      <h1 className="mt-4 text-3xl font-bold">New workspace</h1>
      <p className="mt-1 text-sm text-muted">A workspace groups links for one team or campaign. People only see workspaces they&apos;re added to.</p>

      <div className="mt-6 grid grid-cols-[1fr_280px] gap-6">
        <form onSubmit={submit} className="space-y-6">
          <Card className="space-y-4 p-6">
            <h2 className="font-semibold">Details</h2>
            <Field label="Name" name="name" value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX} required placeholder="Diwali Campaign 2026" />
            <div>
              <label htmlFor="description" className="mb-1.5 block text-sm font-semibold">
                Description <span className="font-normal text-muted">(optional)</span>
              </label>
              <textarea
                id="description"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                maxLength={DESCRIPTION_MAX}
                rows={2}
                placeholder="Sale links for WhatsApp, Instagram and SMS."
                className="w-full rounded-lg border border-line px-3 py-2.5 text-sm outline-none focus:border-brand"
              />
              <p className="mt-1 text-right text-xs text-muted">
                {description.length}/{DESCRIPTION_MAX}
              </p>
            </div>
          </Card>

          <Card className="p-6">
            <h2 className="font-semibold">People</h2>
            <p className="mb-3 mt-1 text-sm text-muted">You&apos;re added as Coordinator automatically. Only admins make someone a Coordinator.</p>
            {people ? <PeoplePicker people={people} picked={picked} onChange={setPicked} /> : <p className="text-sm text-muted">Loading…</p>}
          </Card>

          {error && <Alert>{error}</Alert>}
          <div className="flex justify-end gap-3">
            <ButtonLink href="/workspaces" variant="secondary">
              Cancel
            </ButtonLink>
            <Button type="submit" loading={saving} disabled={!name.trim()}>
              Create workspace
            </Button>
          </div>
        </form>

        <Card className="h-fit p-5">
          <h2 className="font-semibold">Who can do what here</h2>
          <dl className="mt-3 space-y-3 text-sm">
            {(Object.keys(WORKSPACE_ROLE_INFO) as WorkspaceRole[]).map((role) => (
              <div key={role}>
                <dt className="font-semibold capitalize">{role}</dt>
                <dd className="text-muted">{WORKSPACE_ROLE_INFO[role]}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </div>
    </AppShell>
  );
}
