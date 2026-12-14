"use client";

// Forgot password: POST /auth/forgot-password { email }.
// The backend always gives the same answer, so this page can't reveal who has an account.

import Link from "next/link";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { AuthCard } from "@/components/AuthCard";
import { Alert, Button, Field } from "@/components/ui";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await api<{ message: string }>("/auth/forgot-password", { method: "POST", body: { email: email.trim() } });
      setSent(result.message);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <AuthCard>
      <h1 className="text-2xl font-bold">Reset your password</h1>
      <p className="mt-2 text-sm text-muted">
        Type your company email or your personal email. We&apos;ll send a reset link to your personal email.
      </p>
      {sent ? (
        <div className="mt-6 space-y-4">
          <Alert tone="success">{sent}</Alert>
          <p className="text-sm text-muted">Didn&apos;t get it? Check the address and try again in a minute.</p>
          <Button variant="secondary" onClick={() => setSent(null)}>
            Use a different email
          </Button>
        </div>
      ) : (
        <form onSubmit={submit} className="mt-6 space-y-5">
          <Field label="Email" name="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="email" />
          {error && <Alert>{error}</Alert>}
          <Button type="submit" className="w-full" loading={loading}>
            Send reset link
          </Button>
        </form>
      )}
      <p className="mt-6 text-center text-sm">
        <Link href="/login" className="font-medium text-brand">
          ← Back to sign in
        </Link>
      </p>
    </AuthCard>
  );
}
