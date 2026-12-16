"use client";

// Design pages 4 and 5: invite a user, then the "was added" screen (PRD v1.1 FR-I1, FR-I2).
// POST /invites { full_name, email, role, expires_hours, note } → the backend emails them a one-time link.
// POST /invites/preview (same fields) → the email exactly as it will look, shown on the right.
// The email must be on the company's own domain (PRD FR-T3): it's what they'll sign in with.
// (The design hands out a temporary password instead; our backend sends a link, so no password is ever shown.)

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { emailDomain, EXPIRY_CHOICES, NOTE_MAX, ROLE_INFO, type ExpiryHours } from "@/lib/rules";
import type { User } from "@/lib/session";
import { useSession } from "@/lib/useSession";
import { INVITABLE_ROLES } from "@/lib/permissions";
import { AppShell } from "@/components/AppShell";
import { Alert, Button, ButtonLink, Card, Field, PageLoading, RoleBadge } from "@/components/ui";

const ROLES = INVITABLE_ROLES;
const EMPTY = { full_name: "", email: "", role: "viewer" as (typeof ROLES)[number], expires_hours: 48 as ExpiryHours, note: "" };
type Preview = { subject: string; html: string };

export default function InviteUserPage() {
  const session = useSession({ adminOnly: true });
  const [form, setForm] = useState(EMPTY);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [added, setAdded] = useState<{ message: string; user: User } | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);

  // Ask the backend for the email preview, half a second after the admin stops typing.
  const { full_name, role, expires_hours, note } = form;
  useEffect(() => {
    if (!session) return;
    const timer = setTimeout(() => {
      api<Preview>("/invites/preview", { method: "POST", auth: true, body: { full_name, role, expires_hours, note } })
        .then(setPreview)
        .catch(() => setPreview(null)); // e.g. a note that's too long: the form says so already
    }, 500);
    return () => clearTimeout(timer);
  }, [session, full_name, role, expires_hours, note]);

  if (!session) return <PageLoading />;
  const domain = session.user.email.split("@")[1];
  const typedDomain = form.email.includes("@") ? emailDomain(form.email) : "";
  const domainOk = !typedDomain || typedDomain === domain;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await api<{ message: string; user: User }>("/invites", {
        method: "POST",
        auth: true,
        body: { ...form, full_name: form.full_name.trim(), email: form.email.trim() },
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
            {added.user.email} · <RoleBadge role={added.user.role} /> · {added.user.company}
          </p>

          <dl className="mt-6 divide-y divide-line rounded-xl border border-line text-sm">
            <div className="flex justify-between p-4">
              <dt className="text-muted">Invite link</dt>
              <dd className="font-semibold">Emailed to {added.user.email}</dd>
            </div>
            <div className="flex justify-between p-4">
              <dt className="text-muted">Link expires</dt>
              <dd className="font-semibold">in {EXPIRY_CHOICES.find((c) => c.hours === form.expires_hours)?.label}</dd>
            </div>
            <div className="flex justify-between p-4">
              <dt className="text-muted">Signs in with</dt>
              <dd className="font-semibold">{added.user.email}</dd>
            </div>
          </dl>
          <p className="mt-4 text-xs text-muted">
            Nobody sees their password, not even you. They show as <b>Invite sent</b> until they open the link. If it
            expires, resend it from the Users page (up to 5 times a day), or revoke it.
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

      <div className="mt-6 grid grid-cols-[1fr_380px] gap-6">
        <form onSubmit={submit}>
          <Card className="space-y-8 p-6">
            <section>
              <h2 className="mb-4 font-semibold">1 · Who</h2>
              <div className="grid grid-cols-2 gap-4">
                <Field label="Full name" name="full_name" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} required />
                <Field
                  label="Work email"
                  name="email"
                  type="email"
                  value={form.email}
                  onChange={(e) => setForm({ ...form, email: e.target.value })}
                  placeholder={`name@${domain}`}
                  hint={
                    domainOk ? (
                      `The invite link goes here, and it's what they'll sign in with. Only @${domain} addresses.`
                    ) : (
                      <span className="font-medium text-red-600">Only @{domain} addresses can be invited.</span>
                    )
                  }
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
              <h2 className="mb-3 font-semibold">3 · Invite link</h2>
              <p className="mb-1.5 text-sm font-semibold">Link expires after</p>
              <div className="flex gap-2" role="radiogroup">
                {EXPIRY_CHOICES.map((choice) => (
                  <button
                    key={choice.hours}
                    type="button"
                    role="radio"
                    aria-checked={form.expires_hours === choice.hours}
                    onClick={() => setForm({ ...form, expires_hours: choice.hours })}
                    className={`flex-1 rounded-lg border px-3 py-2 text-sm ${form.expires_hours === choice.hours ? "border-brand bg-brand-soft font-semibold" : "border-line bg-white"}`}
                  >
                    {choice.label}
                  </button>
                ))}
              </div>
              <label htmlFor="note" className="mb-1.5 mt-4 block text-sm font-semibold">
                Personal note <span className="font-normal text-muted">(optional, shown in the email)</span>
              </label>
              <textarea
                id="note"
                rows={3}
                maxLength={NOTE_MAX}
                value={form.note}
                onChange={(e) => setForm({ ...form, note: e.target.value })}
                placeholder="e.g. Welcome! Start with the Links page."
                className="w-full rounded-lg border border-line px-3 py-2.5 text-sm outline-none focus:border-brand"
              />
              <p className="mt-1 text-right text-xs text-muted">
                {form.note.length}/{NOTE_MAX}
              </p>
              <ul className="mt-2 space-y-1 text-sm text-muted">
                <li>✓ Works once. Resending cancels the old link.</li>
                <li>✓ They choose their own password. No one else ever sees it.</li>
              </ul>
            </section>

            {error && <Alert>{error}</Alert>}
            <div className="flex justify-end gap-3">
              <ButtonLink href="/admin/users" variant="secondary">
                Cancel
              </ButtonLink>
              <Button type="submit" loading={loading} disabled={!domainOk}>
                Send invite
              </Button>
            </div>
          </Card>
        </form>

        <div className="space-y-4">
          <Card className="overflow-hidden">
            <div className="border-b border-line px-4 py-3">
              <p className="text-xs font-semibold uppercase tracking-wide text-muted">Email preview</p>
              <p className="mt-0.5 truncate text-sm font-semibold" title={preview?.subject}>
                {preview?.subject ?? "…"}
              </p>
            </div>
            {/* sandbox="": the preview can't run scripts or open links. The backend escapes the note anyway. */}
            <iframe title="Invite email preview" sandbox="" srcDoc={preview?.html ?? ""} className="h-[420px] w-full bg-[#f4f4f7]" />
          </Card>
          <Card className="p-5 text-sm">
            <h2 className="font-semibold">What happens next</h2>
            <ol className="mt-3 list-decimal space-y-2 pl-4 text-muted">
              <li>We email the invite link to their work email.</li>
              <li>They show as <b className="text-ink">Invite sent</b>.</li>
              <li>They open the link, set a password, and land on Home signed in.</li>
              <li>Next time they sign in with that email and their password (or an emailed code).</li>
            </ol>
            <p className="mt-4 text-xs text-muted">Only admins can invite people.</p>
          </Card>
        </div>
      </div>
    </AppShell>
  );
}
