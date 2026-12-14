"use client";

// Design page 1: "Create your workspace". The first person becomes the admin.
// POST /companies/register → { name, domain, admin: { full_name, username, personal_email } }
// The admin starts INACTIVE: the backend emails an invite link to the personal email.

import Link from "next/link";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { DOMAIN_RE, USERNAME_RE } from "@/lib/rules";
import { Alert, Button, Field, Logo } from "@/components/ui";

type Registered = { message: string; company: { name: string; domain: string } };

const STEPS = [
  { title: "Your workspace", text: "Name, company domain, you" },
  { title: "Check your email", text: "Open the activation link" },
  { title: "Set your password", text: "You get your company email" },
  { title: "Sign in", text: "Password + emailed code" },
];

export default function SignupPage() {
  const [form, setForm] = useState({ full_name: "", username: "", personal_email: "", name: "", domain: "" });
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState<Registered | null>(null);

  const set = (key: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm({ ...form, [key]: key === "domain" || key === "username" ? e.target.value.toLowerCase() : e.target.value });

  const domainOk = DOMAIN_RE.test(form.domain);
  const usernameOk = USERNAME_RE.test(form.username);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await api<Registered>("/companies/register", {
        method: "POST",
        body: {
          name: form.name.trim(),
          domain: form.domain.trim(),
          admin: { full_name: form.full_name.trim(), username: form.username.trim(), personal_email: form.personal_email.trim() },
        },
      });
      setDone(result);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoading(false);
    }
  }

  const step = done ? 2 : 1;

  return (
    <div className="flex min-h-screen">
      {/* ---------- Left: the navy panel with the steps ---------- */}
      <aside className="hidden w-96 shrink-0 flex-col bg-navy p-8 text-white lg:flex">
        <Logo badge="ADMIN" />
        <h2 className="mt-12 text-2xl font-bold">Set up a workspace for your team</h2>
        <p className="mt-3 text-sm text-slate-300">
          You&apos;ll be the first admin. After setup you invite your maintainers, users and viewers. Each of them gets
          an email link to set their own password.
        </p>
        <ol className="mt-10 space-y-2">
          {STEPS.map((s, i) => {
            const n = i + 1;
            return (
              <li key={s.title} className={`flex gap-3 rounded-lg p-3 ${n === step ? "bg-navy-soft" : ""}`}>
                <span
                  className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                    n < step ? "bg-emerald-600" : n === step ? "bg-brand" : "border border-slate-600 text-slate-400"
                  }`}
                >
                  {n < step ? "✓" : n}
                </span>
                <span>
                  <span className="block text-sm font-semibold">{s.title}</span>
                  <span className="block text-xs text-slate-400">{s.text}</span>
                </span>
              </li>
            );
          })}
        </ol>
        <p className="mt-auto text-sm text-slate-400">
          Already have a workspace?{" "}
          <Link href="/login" className="font-semibold text-indigo-300 underline">
            Sign in
          </Link>
        </p>
      </aside>

      {/* ---------- Right: the form, or "check your email" ---------- */}
      <main className="flex flex-1 justify-center px-6 py-12">
        <div className="w-full max-w-md">
          {done ? (
            <div>
              <p className="text-sm font-semibold text-brand">Step 2 of 4</p>
              <h1 className="mt-1 text-3xl font-bold">Check your email</h1>
              <div className="mt-6">
                <Alert tone="success">{done.message}</Alert>
              </div>
              <p className="mt-4 text-sm text-muted">
                Open the link in that email to set your password. You&apos;ll then get your login email at{" "}
                <b className="text-ink">@{done.company.domain}</b>. The link works for 48 hours.
              </p>
              <p className="mt-4 rounded-lg bg-brand-soft p-3 text-xs text-indigo-900">
                Testing locally? The email is in Mailpit:{" "}
                <a href="http://localhost:8025" target="_blank" rel="noreferrer" className="font-semibold underline">
                  localhost:8025
                </a>
              </p>
            </div>
          ) : (
            <form onSubmit={submit} className="space-y-5">
              <div>
                <p className="text-sm font-semibold text-brand">Step 1 of 4</p>
                <h1 className="mt-1 text-3xl font-bold">Create your workspace</h1>
              </div>

              <Field label="Your full name" name="full_name" value={form.full_name} onChange={set("full_name")} required autoComplete="name" />
              <Field
                label="Username"
                name="username"
                value={form.username}
                onChange={set("username")}
                required
                hint={form.username && !usernameOk ? "3–30 characters: lowercase letters, numbers, dots and underscores." : "Lowercase, like priya.r"}
              />
              <Field
                label="Personal email"
                name="personal_email"
                type="email"
                value={form.personal_email}
                onChange={set("personal_email")}
                required
                autoComplete="email"
                hint="Your activation link, sign-in codes and reset links are sent here."
              />
              <Field
                label="Workspace name"
                name="name"
                value={form.name}
                onChange={set("name")}
                required
                hint="Usually your company or team name."
              />
              <div>
                <Field
                  label="Company email domain"
                  name="domain"
                  prefix="@"
                  value={form.domain}
                  onChange={set("domain")}
                  required
                  placeholder="acme.com"
                />
                {form.domain && (
                  <p className={`mt-1.5 text-xs font-medium ${domainOk ? "text-emerald-700" : "text-red-600"}`}>
                    {domainOk ? `✓ Everyone here gets a login email ending in @${form.domain}` : "Use a domain like acme.com or company.co.in"}
                  </p>
                )}
                <p className="mt-1.5 text-xs text-muted">
                  We build each person&apos;s login email from their initials, e.g. <span className="font-mono">pr4821@{form.domain || "acme.com"}</span>.
                  The sign-in page uses this domain to find your workspace.
                </p>
              </div>

              {error && <Alert>{error}</Alert>}
              <Button type="submit" className="w-full" loading={loading} disabled={!domainOk || !usernameOk}>
                Create workspace
              </Button>
              <p className="text-center text-sm text-muted lg:hidden">
                Already have a workspace?{" "}
                <Link href="/login" className="font-semibold text-brand">
                  Sign in
                </Link>
              </p>
            </form>
          )}
        </div>
      </main>
    </div>
  );
}
