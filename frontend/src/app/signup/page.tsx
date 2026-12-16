"use client";

// Design page 1: "Create your workspace". The first person becomes the company's admin (PRD FR-A1).
//   1. company name, your name, work email, password → POST /auth/signup         (a 6-digit code is emailed)
//   2. the code                                       → POST /auth/signup/verify  (account active, signed in)
//   "Send a new code"                                 → POST /auth/signup/resend  (60-second cooldown)
// The company's domain comes from the work email: riya@acme.in → acme.in. Free addresses (gmail.com…) can't
// start a company, and a domain that already has one is told to ask its admin for an invite.

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { emailDomain, isPublicDomain, passwordChecks, personalParts } from "@/lib/rules";
import { saveSession, type SignedIn } from "@/lib/session";
import { Alert, Button, Field, Logo } from "@/components/ui";

type Started = { message: string; otp_expires_in_minutes: number };

const RESEND_SECONDS = 60; // OTP_RESEND_SECONDS on the backend

const STEPS = [
  { title: "Your company", text: "Name, you, your work email" },
  { title: "Confirm your email", text: "Type the 6-digit code" },
  { title: "Invite your team", text: "Coordinators, members, viewers" },
];

export default function SignupPage() {
  const router = useRouter();
  const [form, setForm] = useState({ company_name: "", full_name: "", email: "", password: "", confirm_password: "" });
  const [code, setCode] = useState("");
  const [started, setStarted] = useState<Started | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [resendIn, setResendIn] = useState(0); // seconds until "Send a new code" works

  useEffect(() => {
    if (resendIn <= 0) return;
    const timer = setTimeout(() => setResendIn((n) => n - 1), 1000);
    return () => clearTimeout(timer);
  }, [resendIn]);

  const set = (key: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [key]: e.target.value });

  const domain = form.email.includes("@") ? emailDomain(form.email) : "";
  const publicDomain = !!domain && isPublicDomain(domain);
  const checks = passwordChecks(form.password, form.confirm_password, personalParts(form.email.split("@")[0], form.full_name, form.company_name, domain));
  const ready = !!domain && !publicDomain && checks.every((c) => c.ok);

  async function start(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await api<Started>("/auth/signup", {
        method: "POST",
        body: { ...form, company_name: form.company_name.trim(), full_name: form.full_name.trim(), email: form.email.trim() },
      });
      setStarted(result);
      setInfo(result.message);
      setResendIn(RESEND_SECONDS);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoading(false);
    }
  }

  async function verify(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await api<SignedIn>("/auth/signup/verify", { method: "POST", body: { email: form.email.trim(), otp: code } });
      saveSession(result); // the backend set the session cookie
      router.replace("/admin/users/new"); // next: invite the team
    } catch (e) {
      setError((e as ApiError).message);
      setLoading(false);
    }
  }

  async function resend() {
    setError(null);
    try {
      const result = await api<Started>("/auth/signup/resend", { method: "POST", body: { email: form.email.trim() } });
      setInfo(result.message);
      setCode("");
      setResendIn(RESEND_SECONDS);
    } catch (e) {
      setError((e as ApiError).message);
    }
  }

  const step = started ? 2 : 1;

  return (
    <div className="flex min-h-screen">
      {/* ---------- Left: the navy panel with the steps ---------- */}
      <aside className="hidden w-96 shrink-0 flex-col bg-navy p-8 text-white lg:flex">
        <Logo badge="ADMIN" />
        <h2 className="mt-12 text-2xl font-bold">Set up Snip for your company</h2>
        <p className="mt-3 text-sm text-slate-300">
          You&apos;ll be the first admin. Your work email&apos;s domain becomes your company&apos;s: only people with an
          address there can be invited.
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
          Already on Snip?{" "}
          <Link href="/login" className="font-semibold text-indigo-300 underline">
            Sign in
          </Link>
        </p>
      </aside>

      {/* ---------- Right: the form, then the code ---------- */}
      <main className="flex flex-1 justify-center px-6 py-12">
        <div className="w-full max-w-md">
          {started ? (
            <form onSubmit={verify} className="space-y-5">
              <div>
                <p className="text-sm font-semibold text-brand">Step 2 of 3</p>
                <h1 className="mt-1 text-3xl font-bold">Confirm your email</h1>
              </div>
              {info && <Alert tone="success">{info}</Alert>}
              <Field
                label="6-digit code"
                name="otp"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
                required
                hint={`It works once and expires in ${started.otp_expires_in_minutes} minutes.`}
              />
              {error && <Alert>{error}</Alert>}
              <Button type="submit" className="w-full" loading={loading} disabled={code.length !== 6}>
                Create {form.company_name.trim() || "company"}
              </Button>
              <div className="flex items-center justify-between text-sm">
                <button type="button" className="font-semibold text-brand disabled:text-muted" onClick={resend} disabled={resendIn > 0}>
                  {resendIn > 0 ? `Send a new code in ${resendIn}s` : "Send a new code"}
                </button>
                <button
                  type="button"
                  className="text-muted underline"
                  onClick={() => {
                    setStarted(null);
                    setError(null);
                    setCode("");
                  }}
                >
                  Change details
                </button>
              </div>
              <p className="rounded-lg bg-brand-soft p-3 text-xs text-indigo-900">
                Testing locally? The email is in Mailpit:{" "}
                <a href="http://localhost:8025" target="_blank" rel="noreferrer" className="font-semibold underline">
                  localhost:8025
                </a>
              </p>
            </form>
          ) : (
            <form onSubmit={start} className="space-y-5">
              <div>
                <p className="text-sm font-semibold text-brand">Step 1 of 3</p>
                <h1 className="mt-1 text-3xl font-bold">Create your company</h1>
              </div>

              <Field label="Company name" name="company_name" value={form.company_name} onChange={set("company_name")} required autoComplete="organization" />
              <Field label="Your full name" name="full_name" value={form.full_name} onChange={set("full_name")} required autoComplete="name" />
              <div>
                <Field label="Work email" name="email" type="email" value={form.email} onChange={set("email")} required autoComplete="email" placeholder="you@company.com" />
                {domain && (
                  <p className={`mt-1.5 text-xs font-medium ${publicDomain ? "text-red-600" : "text-emerald-700"}`}>
                    {publicDomain
                      ? `@${domain} is a free email provider. Use your company address.`
                      : `✓ Your company's domain will be @${domain}. Only addresses there can be invited.`}
                  </p>
                )}
              </div>
              <Field label="Password" name="password" type="password" value={form.password} onChange={set("password")} required autoComplete="new-password" />
              <Field label="Confirm password" name="confirm_password" type="password" value={form.confirm_password} onChange={set("confirm_password")} required autoComplete="new-password" />
              {form.password && (
                <ul className="grid grid-cols-2 gap-1 text-xs">
                  {checks.map((c) => (
                    <li key={c.label} className={c.ok ? "text-emerald-700" : "text-muted"}>
                      {c.ok ? "✓" : "○"} {c.label}
                    </li>
                  ))}
                </ul>
              )}

              {error && <Alert>{error}</Alert>}
              <Button type="submit" className="w-full" loading={loading} disabled={!ready}>
                Email me a code
              </Button>
              <p className="text-center text-sm text-muted lg:hidden">
                Already on Snip?{" "}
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
