"use client";

// The page an emailed link opens (design page 9), for both kinds of link:
//   purpose "invite" → /auth/activate?token=…        → POST /auth/activate        { token, password, confirm_password }
//   purpose "reset"  → /auth/reset-password?token=…  → POST /auth/reset-password  { token, new_password, confirm_password }
// First it asks GET /auth/link who the link belongs to, so it can greet them, or say exactly why the
// link can't be used: made up or replaced, already used, revoked, expired, or the account is disabled (PRD FR-I6).
// Activating signs you in at once (FR-I5): the link proved you own the inbox, so you land on Home.

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { passwordChecks, passwordStrength, personalParts, timeLeft } from "@/lib/rules";
import { saveSession, type SignedIn } from "@/lib/session";
import { AuthCard } from "./AuthCard";
import { Alert, Button, ButtonLink, Field } from "./ui";

type LinkInfo = {
  full_name: string;
  company: string;
  role: string;
  invited_by: string | null; // null: they registered the company themselves
  email: string; // what they'll sign in with
  email_verified: boolean; // opening the link proved they own the inbox
  note: string | null; // the admin's personal note, if any
  expires_at: string;
};
type Done = { message: string; email?: string };

// The page's title for each reason a link can't be used (error codes from services/auth/magic_link.py).
const WHY_TITLE: Record<string, string> = {
  INVITE_LINK_USED: "This invite was already used",
  INVITE_LINK_REVOKED: "This invite was cancelled",
  INVITE_LINK_EXPIRED: "This invite has expired",
  RESET_LINK_USED: "This reset link was already used",
  RESET_LINK_REVOKED: "This reset link was cancelled",
  RESET_LINK_EXPIRED: "This reset link has expired",
  ACCOUNT_DISABLED: "This account is disabled",
};

export function SetPasswordFlow({ purpose }: { purpose: "invite" | "reset" }) {
  const token = useSearchParams().get("token") ?? "";
  const router = useRouter();
  const [info, setInfo] = useState<LinkInfo | null>(null);
  const [linkError, setLinkError] = useState<{ code: string; message: string } | null>(
    token ? null : { code: "NO_TOKEN", message: "This link has no token in it." },
  );
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState<Done | null>(null);

  useEffect(() => {
    if (!token) return;
    api<LinkInfo>(`/auth/link?purpose=${purpose}&token=${encodeURIComponent(token)}`)
      .then(setInfo)
      .catch((e: ApiError) => setLinkError({ code: e.error, message: e.message }));
  }, [token, purpose]);

  const checks = passwordChecks(password, confirm, personalParts(info?.email.split("@")[0], info?.full_name, info?.company));
  const strength = passwordStrength(password);
  const isInvite = purpose === "invite";

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const body = isInvite
        ? { token, password, confirm_password: confirm }
        : { token, new_password: password, confirm_password: confirm };
      if (isInvite) {
        const result = await api<SignedIn>("/auth/activate", { method: "POST", body });
        saveSession(result); // signed in: straight to Home
        router.replace("/home");
        return;
      }
      setDone(await api<Done>("/auth/reset-password", { method: "POST", body }));
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setLoading(false);
    }
  }

  // ---------- The link can't be used: say which way (design page 8, PRD FR-I6) ----------
  if (linkError) {
    const known = WHY_TITLE[linkError.code];
    const used = linkError.code.endsWith("_LINK_USED");
    return (
      <AuthCard>
        <p className="text-sm font-semibold text-red-700">{isInvite ? "Invite link" : "Reset link"}</p>
        <h1 className="mt-1 text-2xl font-bold" data-testid="link-problem">
          {known ?? "This link can't be used"}
        </h1>
        <p className="mt-3 text-sm text-muted">{linkError.message}</p>
        {!known && (
          <p className="mt-3 text-sm">
            <b>What to do:</b>{" "}
            {isInvite
              ? "ask your workspace admin to resend your invite. The new link replaces this one."
              : "ask your admin for a new reset link, or reset it yourself with an emailed code."}
          </p>
        )}
        <div className="mt-6 flex gap-3">
          {!isInvite && !used && linkError.code !== "ACCOUNT_DISABLED" && <ButtonLink href="/forgot-password">Reset with a code</ButtonLink>}
          <ButtonLink href="/login" variant="secondary">
            Back to sign in
          </ButtonLink>
        </div>
      </AuthCard>
    );
  }

  if (!info) return <AuthCard>Checking your link…</AuthCard>;

  // ---------- Saved ----------
  if (done) {
    return (
      <AuthCard>
        <Steps current={3} isInvite={isInvite} />
        <h1 className="text-2xl font-bold">{isInvite ? "Your account is active" : "Password saved"}</h1>
        <p className="mt-2 text-sm text-muted">{done.message}</p>
        {done.email && (
          <div className="mt-5 rounded-xl bg-brand-soft p-4 text-center">
            <p className="text-xs font-semibold uppercase tracking-wide text-brand">Sign in with</p>
            <p className="mt-1 font-mono text-lg font-bold" data-testid="login-email">
              {done.email}
            </p>
          </div>
        )}
        <ButtonLink
          href={done.email ? `/login?email=${encodeURIComponent(done.email)}` : "/login"}
          className="mt-6 w-full"
        >
          Continue to sign in
        </ButtonLink>
      </AuthCard>
    );
  }

  // ---------- The form ----------
  return (
    <AuthCard>
      <Steps current={2} isInvite={isInvite} />
      <h1 className="text-2xl font-bold">{isInvite ? "Set your password" : "Choose a new password"}</h1>
      {isInvite && info.email_verified && (
        <p className="mt-2 inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-xs font-semibold text-emerald-700">
          ✓ {info.email} verified
        </p>
      )}
      <p className="mt-2 text-sm text-muted">
        {isInvite ? (
          <>
            Hi {info.full_name},{" "}
            {info.invited_by ? (
              <>
                {info.invited_by} added you to <b className="text-ink">{info.company}</b> as {info.role === "admin" ? "an" : "a"}{" "}
                <b className="text-ink">{info.role}</b>.
              </>
            ) : (
              <>
                you registered <b className="text-ink">{info.company}</b>. You&apos;re its first admin.
              </>
            )}{" "}
            Choose your own password to finish. This link stops working as soon as you save.
          </>
        ) : (
          <>
            For <b className="text-ink">{info.full_name}</b> at <b className="text-ink">{info.company}</b>. This link
            works once.
          </>
        )}{" "}
        It expires {timeLeft(info.expires_at)}.
      </p>
      {isInvite && info.note && (
        <blockquote className="mt-4 border-l-2 border-brand bg-brand-soft px-3 py-2 text-sm">
          <b>{info.invited_by} wrote:</b>
          <span className="mt-0.5 block whitespace-pre-line">{info.note}</span>
        </blockquote>
      )}

      <form onSubmit={submit} className="mt-6 space-y-4">
        <div>
          <Field
            label={isInvite ? "Password" : "New password"}
            name="password"
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          {strength.label && (
            <div className="mt-2 flex items-center gap-2">
              <div className="h-1.5 flex-1 rounded-full bg-gray-100">
                <div
                  className={`h-1.5 rounded-full ${["", "bg-red-500", "bg-amber-500", "bg-emerald-600"][strength.score]}`}
                  style={{ width: `${(strength.score / 3) * 100}%` }}
                />
              </div>
              <span className="text-xs font-semibold text-muted">{strength.label}</span>
            </div>
          )}
        </div>
        <Field
          label="Type it again"
          name="confirm"
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={(e) => setConfirm(e.target.value)}
          required
        />
        <ul className="space-y-1 text-sm">
          {checks.map((check) => (
            <li key={check.label} className={check.ok ? "text-emerald-700" : "text-muted"}>
              {check.ok ? "✓" : "✕"} {check.label}
            </li>
          ))}
          {!isInvite && <li className="text-muted">• Different from your current password</li>}
        </ul>
        {error && <Alert>{error}</Alert>}
        <Button type="submit" className="w-full" loading={loading} disabled={!checks.every((c) => c.ok)}>
          {isInvite ? "Save password and activate" : "Save new password"}
        </Button>
      </form>
    </AuthCard>
  );
}

function Steps({ current, isInvite }: { current: number; isInvite: boolean }) {
  const labels = [isInvite ? "Invite link" : "Reset link", "Your password", isInvite ? "You're in" : "Sign in"];
  return (
    <ol className="mb-6 flex items-center gap-2 text-xs font-medium">
      {labels.map((label, i) => {
        const n = i + 1;
        const state = n < current ? "done" : n === current ? "now" : "next";
        return (
          <li key={label} className="flex items-center gap-2">
            <span
              className={`flex h-6 w-6 items-center justify-center rounded-full ${
                state === "done" ? "bg-emerald-600 text-white" : state === "now" ? "bg-brand text-white" : "bg-gray-100 text-muted"
              }`}
            >
              {state === "done" ? "✓" : n}
            </span>
            <span className={state === "next" ? "text-muted" : ""}>{label}</span>
            {n < labels.length && <span className="mx-1 h-px w-5 bg-line" />}
          </li>
        );
      })}
    </ol>
  );
}
