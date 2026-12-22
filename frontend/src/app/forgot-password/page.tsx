"use client";

// Forgot password, in two steps (backend: routes/auth/password.py):
//   1. your work email            → POST /auth/forgot-password        (a 6-digit code is emailed)
//   2. the code + a new password  → POST /auth/forgot-password/reset
// Step 1 always gets the same answer, so this page can't reveal who has an account.
// Saving the new password signs you out on every browser; then you sign in again.

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { passwordChecks, personalParts } from "@/lib/rules";
import { AuthCard } from "@/components/AuthCard";
import { Alert, Button, ButtonLink, Field } from "@/components/ui";

const RESEND_SECONDS = 60; // OTP_RESEND_SECONDS on the backend

export default function ForgotPasswordPage() {
  const [step, setStep] = useState<"email" | "code" | "done">("email");
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [info, setInfo] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [resendIn, setResendIn] = useState(0);

  useEffect(() => {
    if (resendIn <= 0) return;
    const timer = setTimeout(() => setResendIn(resendIn - 1), 1000);
    return () => clearTimeout(timer);
  }, [resendIn]);

  const checks = passwordChecks(password, confirm, personalParts(email.split("@")[0]));

  async function run(work: () => Promise<void>) {
    setError(null);
    setLoading(true);
    try {
      await work();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoading(false);
    }
  }

  const sendCode = (event?: React.FormEvent) => {
    event?.preventDefault();
    run(async () => {
      const result = await api<{ message: string }>("/auth/forgot-password", { method: "POST", body: { email: email.trim() } });
      setInfo(result.message);
      setStep("code");
      setResendIn(RESEND_SECONDS);
    });
  };

  const save = (event: React.FormEvent) => {
    event.preventDefault();
    run(async () => {
      const body = { email: email.trim(), otp: code, new_password: password, confirm_password: confirm };
      const result = await api<{ message: string }>("/auth/forgot-password/reset", { method: "POST", body });
      setInfo(result.message);
      setStep("done");
    });
  };

  return (
    <AuthCard>
      <h1 className="text-2xl font-bold">{step === "done" ? "Password changed" : "Reset your password"}</h1>

      {step === "email" && (
        <>
          <p className="mt-2 text-sm text-muted">Type your work email. We&apos;ll email you a 6-digit code.</p>
          <form onSubmit={sendCode} className="mt-6 space-y-5">
            <Field label="Work email" name="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="email" />
            {error && <Alert>{error}</Alert>}
            <Button type="submit" className="w-full" loading={loading}>
              Email me a code
            </Button>
          </form>
        </>
      )}

      {step === "code" && (
        <form onSubmit={save} className="mt-6 space-y-5">
          {info && <Alert tone="info">{info}</Alert>}
          <Field
            label="6-digit code"
            name="otp"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            required
          />
          <Field label="New password" name="new_password" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          <Field label="Type it again" name="confirm_password" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required />
          <ul className="space-y-1 text-sm">
            {checks.map((check) => (
              <li key={check.label} className={check.ok ? "text-green-700" : "text-muted"}>
                {check.ok ? "✓" : "✕"} {check.label}
              </li>
            ))}
          </ul>
          {error && <Alert>{error}</Alert>}
          <Button type="submit" className="w-full" loading={loading} disabled={code.length !== 6 || !checks.every((c) => c.ok)}>
            Save new password
          </Button>
          <div className="flex justify-between text-sm text-muted">
            <button type="button" className="underline hover:text-ink" onClick={() => { setStep("email"); setError(null); }}>
              Use a different email
            </button>
            <button type="button" className="underline hover:text-ink disabled:no-underline" onClick={() => sendCode()} disabled={resendIn > 0 || loading}>
              {resendIn > 0 ? `Resend in ${resendIn}s` : "Send a new code"}
            </button>
          </div>
        </form>
      )}

      {step === "done" && (
        <div className="mt-6 space-y-4">
          <Alert tone="success">{info}</Alert>
          <ButtonLink href={`/login?email=${encodeURIComponent(email.trim())}`} className="w-full">
            Sign in
          </ButtonLink>
        </div>
      )}

      {step !== "done" && (
        <p className="mt-6 text-center text-sm">
          <Link href="/login" className="font-medium text-brand">
            ← Back to sign in
          </Link>
        </p>
      )}
    </AuthCard>
  );
}
