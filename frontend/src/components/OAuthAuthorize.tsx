"use client";

// Login with Snip, handshake 1, as the person sees it:
//   1. check the link              GET  /oauth/authorize/check   (bad app or address → an error, no redirect)
//   2. not signed in to Snip?      the normal Snip sign-in: password, or an emailed code (admins: both).
//                                  It sets the same session cookie as Snip itself, so the next app skips this step
//   3. not on the app's list?      "You don't have access"
//   4. first time for this app?    the consent screen: Allow or Deny
//   5. Allow (or allowed before)   POST /oauth/authorize → back to the app with ?code=…&state=…
//      Deny / Cancel               POST /oauth/authorize → back to the app with ?error=access_denied&state=…
// The cookie is HttpOnly: this page never sees it. The browser sends it with every /api call by itself.

import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { clearSession, saveSession, type SignedIn } from "@/lib/session";
import { AuthCard } from "./AuthCard";
import { Alert, Button, Field, PageLoading } from "./ui";

const KEYS = ["response_type", "client_id", "redirect_uri", "scope", "state", "nonce", "code_challenge", "code_challenge_method"] as const;

type Check = {
  project: { name: string; company: string };
  scopes: string[];
  user: { full_name: string; email: string } | null;
  allowed: boolean | null;
  role: "admin" | "viewer" | null;
  consented: boolean;
};

export function OAuthAuthorize() {
  const search = useSearchParams();
  const query = search.toString();
  const [check, setCheck] = useState<Check | null>(null);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const autoApproved = useRef(false);

  // The link's values, sent back to the backend with every decision.
  const request = useMemo(() => Object.fromEntries(KEYS.map((key) => [key, search.get(key) ?? ""])), [search]);

  const load = useCallback(() => {
    api<Check>(`/oauth/authorize/check?${query}`)
      .then(setCheck)
      .catch((e: ApiError) => setLinkError(e.message));
  }, [query]);

  useEffect(load, [load]);

  /** Allow or deny: the backend answers where to go (with the code, or with access_denied). */
  const decide = useCallback(
    async (approve: boolean) => {
      setBusy(true);
      setError(null);
      try {
        const { redirect } = await api<{ redirect: string }>("/oauth/authorize", { method: "POST", body: { ...request, approve } });
        window.location.assign(redirect); // leave Snip: back to the app
      } catch (e) {
        const err = e as ApiError;
        if (err.error === "SESSION_MISSING") load(); // the session ran out: show the sign-in form again
        setError(err.message);
        setBusy(false);
      }
    },
    [request, load],
  );

  // Said "Allow" before → no consent screen, straight back to the app.
  useEffect(() => {
    if (check?.user && check.allowed && check.consented && !autoApproved.current) {
      autoApproved.current = true;
      decide(true);
    }
  }, [check, decide]);

  async function useAnotherAccount() {
    await api("/auth/logout", { method: "POST" }).catch(() => null); // signs out of Snip in this browser
    clearSession();
    setError(null);
    setCheck(null);
    load();
  }

  if (linkError) {
    return (
      <AuthCard badge="LOGIN WITH SNIP">
        <h1 className="text-xl font-bold">This sign-in link doesn&apos;t work</h1>
        <div className="mt-4">
          <Alert>{linkError}</Alert>
        </div>
        <p className="mt-4 text-sm text-muted">Go back to the app and try signing in again. If it keeps happening, tell the app&apos;s owner.</p>
      </AuthCard>
    );
  }
  if (!check) return <PageLoading />;

  const app = check.project.name;

  // ---------- Not signed in to Snip ----------
  if (!check.user) {
    return (
      <AuthCard badge="LOGIN WITH SNIP">
        <h1 className="text-xl font-bold">Sign in to continue to {app}</h1>
        <p className="mt-1 text-sm text-muted">Use your Snip account. {app} never sees your password.</p>
        <SignIn onSignedIn={() => { setError(null); load(); }} />
        <button type="button" disabled={busy} onClick={() => decide(false)} className="mt-6 text-sm text-muted underline hover:text-ink">
          Cancel and go back to {app}
        </button>
        {error && <div className="mt-4"><Alert>{error}</Alert></div>}
      </AuthCard>
    );
  }

  const signedInAs = (
    <p className="mt-6 border-t border-line pt-4 text-xs text-muted">
      Signed in to Snip as <b className="text-ink">{check.user.full_name}</b> ({check.user.email}) ·{" "}
      <button type="button" onClick={useAnotherAccount} className="underline hover:text-ink">
        Use another account
      </button>
    </p>
  );

  // ---------- Signed in, but not on the app's list ----------
  if (!check.allowed) {
    return (
      <AuthCard badge="LOGIN WITH SNIP">
        <h1 className="text-xl font-bold">You don&apos;t have access to {app}</h1>
        <p className="mt-2 text-sm text-muted">
          Only people {check.project.company} added to {app} in Snip Cloud can sign in to it. Ask its owner to add you.
        </p>
        {error && <div className="mt-4"><Alert>{error}</Alert></div>}
        <div className="mt-6">
          <Button variant="secondary" loading={busy} onClick={() => decide(false)}>
            Back to {app}
          </Button>
        </div>
        {signedInAs}
      </AuthCard>
    );
  }

  // ---------- Allowed before: on the way back ----------
  if (check.consented && !error) {
    return (
      <AuthCard badge="LOGIN WITH SNIP">
        <p className="text-sm text-muted">Signing you in to {app}…</p>
      </AuthCard>
    );
  }

  // ---------- First time: the consent screen ----------
  return (
    <AuthCard badge="LOGIN WITH SNIP">
      <h1 className="text-xl font-bold">{app} wants to sign you in with Snip</h1>
      <p className="mt-1 text-sm text-muted">An app registered by {check.project.company}. If you allow it, {app} will get:</p>
      <ul className="mt-4 space-y-2 rounded-xl border border-line p-4 text-sm">
        {check.scopes.includes("profile") && <li>✓ Your name: {check.user.full_name}</li>}
        {check.scopes.includes("email") && <li>✓ Your Snip email: {check.user.email}</li>}
        <li>
          ✓ Your role on {app}: <b className="capitalize">{check.role}</b>
        </li>
        <li>✓ A Snip id for you, so {app} knows it&apos;s you next time</li>
      </ul>
      <p className="mt-3 text-xs text-muted">{app} never gets your password. Snip remembers your answer, so you&apos;ll only be asked once.</p>
      {error && <div className="mt-4"><Alert>{error}</Alert></div>}
      <div className="mt-6 flex gap-3">
        <Button variant="secondary" disabled={busy} onClick={() => decide(false)}>
          Deny
        </Button>
        <Button loading={busy} onClick={() => decide(true)}>
          Allow
        </Button>
      </div>
      {signedInAs}
    </AuthCard>
  );
}

// ---------- Sign in to Snip: a password, or an emailed code (admins: password, then a code) ----------

type CodeSent = { message: string };

function SignIn({ onSignedIn }: { onSignedIn: () => void }) {
  const [method, setMethod] = useState<"password" | "code">("password");
  const [step, setStep] = useState<"password" | "code">("password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [info, setInfo] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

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

  const done = (result: SignedIn) => {
    saveSession(result); // Snip's own pages know you're signed in too
    onSignedIn(); // the cookie is set: check the request again, now as this person
  };

  const sendPassword = (event: React.FormEvent) => {
    event.preventDefault();
    run(async () => {
      if (method === "code") {
        setInfo((await api<CodeSent>("/auth/code", { method: "POST", body: { email: email.trim() } })).message);
        setStep("code");
        return;
      }
      const result = await api<SignedIn | CodeSent>("/auth/login", { method: "POST", body: { email: email.trim(), password } });
      setPassword("");
      if ("user" in result) return done(result); // signed in with the password alone
      setInfo(result.message); // an admin: now the code
      setStep("code");
    });
  };

  const sendCode = (event: React.FormEvent) => {
    event.preventDefault();
    run(async () => {
      const path = method === "code" ? "/auth/code/verify" : "/auth/login/verify";
      done(await api<SignedIn>(path, { method: "POST", body: { email: email.trim(), otp: code } }));
    });
  };

  const resend = () =>
    run(async () => {
      const path = method === "code" ? "/auth/code" : "/auth/login/resend";
      setInfo((await api<CodeSent>(path, { method: "POST", body: { email: email.trim() } })).message);
    });

  return (
    <div className="mt-6">
      {step === "password" ? (
        <form onSubmit={sendPassword} className="space-y-4">
          <Field label="Work email" name="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
          {method === "password" && (
            <Field label="Password" name="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          )}
          {error && <Alert>{error}</Alert>}
          <Button type="submit" loading={loading} className="w-full">
            {method === "code" ? "Email me a code" : "Continue"}
          </Button>
          <button
            type="button"
            onClick={() => { setMethod(method === "code" ? "password" : "code"); setError(null); }}
            className="w-full text-center text-sm text-muted underline hover:text-ink"
          >
            {method === "code" ? "Use your password instead" : "Email me a sign-in code instead"}
          </button>
        </form>
      ) : (
        <form onSubmit={sendCode} className="space-y-4">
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
          {error && <Alert>{error}</Alert>}
          <Button type="submit" loading={loading} disabled={code.length !== 6} className="w-full">
            Sign in
          </Button>
          <div className="flex justify-between text-sm text-muted">
            <button type="button" onClick={() => { setStep("password"); setCode(""); setError(null); }} className="underline hover:text-ink">
              Use another email
            </button>
            <button type="button" onClick={resend} className="underline hover:text-ink">
              Send a new code
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
