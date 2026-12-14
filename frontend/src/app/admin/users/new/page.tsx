"use client";

// Design pages 4 and 5: invite a user, then the "was added" screen.
// POST /invites { full_name, username, personal_email, role } → the backend emails them a 48-hour link.
// (The design hands out a temporary password instead; our backend sends a link, so no password is ever shown.)

import Link from "next/link";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { ROLE_INFO, USERNAME_RE } from "@/lib/rules";
import type { User } from "@/lib/session";
import { useSession } from "@/lib/useSession";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, ButtonLink, Card, Field, PageLoading, RoleBadge } from "@/components/ui";

const ROLES = ["maintainer", "user", "viewer"] as const;
const EMPTY = { full_name: "", username: "", personal_email: "", role: "viewer" as (typeof ROLES)[number] };

export default function InviteUserPage() {
  const session = useSession({ adminOnly: true });
  const [form, setForm] = useState(EMPTY);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [added, setAdded] = useState<{ message: string; user: User } | null>(null);

  if (!session) return <PageLoading />;
  const domain = session.user.company_email?.split("@")[1];
  const usernameOk = USERNAME_RE.test(form.username);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await api<{ message: string; user: User }>("/invites", {
        method: "POST",
        auth: true,
        body: { ...form, full_name: form.full_name.trim(), personal_email: form.personal_email.trim() },
      });
      setAdded(result);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoading(false);
    }
  }

  // ---------- Design page 5: "was added" ----------
  if (added) {
    return (
      <AppShell session={session} variant="admin">
        <Card className="mx-auto mt-6 max-w-xl p-8">
          <div className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700">✓</div>
          <h1 className="mt-4 text-2xl font-bold">{added.user.full_name} was invited</h1>
          <p className="mt-1 text-sm text-muted">
            @{added.user.username} · <RoleBadge role={added.user.role} /> · {added.user.company}
          </p>

          <dl className="mt-6 divide-y divide-line rounded-xl border border-line text-sm">
            <div className="flex justify-between p-4">
              <dt className="text-muted">Invite link</dt>
              <dd className="font-semibold">Emailed to {added.user.personal_email}</dd>
            </div>
            <div className="flex justify-between p-4">
              <dt className="text-muted">Link expires</dt>
              <dd className="font-semibold">in 48 hours</dd>
            </div>
            <div className="flex justify-between p-4">
              <dt className="text-muted">Login email</dt>
              <dd className="font-semibold">made when they set a password (…@{domain})</dd>
            </div>
          </dl>
          <p className="mt-4 text-xs text-muted">
            Nobody sees their password, not even you. They show as <b>Waiting for activation</b> until they open the
            link. If it expires, send a new one from the Users page.
          </p>

          <div className="mt-6 flex gap-3">
            <Button variant="secondary" onClick={() => { setAdded(null); setForm(EMPTY); }}>
              Invite another
            </Button>
            <ButtonLink href="/admin/users">Done</ButtonLink>
          </div>
        </Card>
      </AppShell>
    );
  }

  // ---------- Design page 4: the form ----------
  return (
    <AppShell session={session} variant="admin">
      <Link href="/admin/users" className="text-sm text-muted">
        ← Users
      </Link>
      <h1 className="mt-2 text-3xl font-bold">Invite user</h1>
      <p className="mt-1 text-sm text-muted">They get an email link and set their own password the first time.</p>

      <div className="mt-6 grid grid-cols-[1fr_300px] gap-6">
        <form onSubmit={submit}>
          <Card className="space-y-8 p-6">
            <section>
              <h2 className="mb-4 font-semibold">1 · Who</h2>
              <div className="grid grid-cols-2 gap-4">
                <Field label="Full name" name="full_name" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} required />
                <Field
                  label="Username"
                  name="username"
                  value={form.username}
                  onChange={(e) => setForm({ ...form, username: e.target.value.toLowerCase() })}
                  hint={form.username && !usernameOk ? "3–30: lowercase letters, numbers, . and _" : undefined}
                  required
                />
                <Field
                  label="Personal email"
                  name="personal_email"
                  type="email"
                  className="col-span-2"
                  value={form.personal_email}
                  onChange={(e) => setForm({ ...form, personal_email: e.target.value })}
                  hint={`The invite link goes here. Their login email at @${domain} is made when they activate.`}
                  required
                />
              </div>
            </section>

            <section>
              <h2 className="mb-4 font-semibold">2 · Role</h2>
              <div className="grid grid-cols-3 gap-3" role="radiogroup">
                {ROLES.map((role) => (
                  <button
                    key={role}
                    type="button"
                    role="radio"
                    aria-checked={form.role === role}
                    onClick={() => setForm({ ...form, role })}
                    className={`rounded-xl border p-4 text-left ${form.role === role ? "border-brand bg-brand-soft ring-2 ring-brand/20" : "border-line bg-white"}`}
                  >
                    <p className="font-semibold">{ROLE_INFO[role].title}</p>
                    <p className="mt-1 text-xs text-muted">{ROLE_INFO[role].text}</p>
                  </button>
                ))}
              </div>
            </section>

            <section>
              <h2 className="mb-2 font-semibold">3 · Invite link</h2>
              <ul className="space-y-1 text-sm text-muted">
                <li>✓ Expires after 48 hours</li>
                <li>✓ Works once. Sending a new one cancels the old one.</li>
                <li>✓ They choose their own password. No one else ever sees it.</li>
              </ul>
            </section>

            {error && <Alert>{error}</Alert>}
            <div className="flex justify-end gap-3">
              <ButtonLink href="/admin/users" variant="secondary">
                Cancel
              </ButtonLink>
              <Button type="submit" loading={loading} disabled={!usernameOk}>
                Send invite
              </Button>
            </div>
          </Card>
        </form>

        <Card className="h-fit p-5 text-sm">
          <h2 className="font-semibold">What happens next</h2>
          <ol className="mt-3 list-decimal space-y-2 pl-4 text-muted">
            <li>We email the invite link to their personal email.</li>
            <li>They show as <b className="text-ink">Waiting for activation</b>.</li>
            <li>They open the link and set a password.</li>
            <li>We make their login email, like <span className="font-mono">ab1234@{domain}</span>, and email it to them.</li>
            <li>They sign in with it, plus a code we email each time.</li>
          </ol>
          <p className="mt-4 text-xs text-muted">Only admins can invite people.</p>
        </Card>
      </div>
    </AppShell>
  );
}
