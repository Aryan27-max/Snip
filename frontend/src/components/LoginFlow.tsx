"use client";

// Sign in with your work email, one of three ways (backend: routes/auth/auth.py):
//   password            → POST /auth/login          members, coordinators, viewers: signed in at once
//                                                    admins: a code is emailed, then POST /auth/login/verify
//   an emailed code     → POST /auth/code, then POST /auth/code/verify     (not for admins)
//   Continue with Google (GoogleButton.tsx)
// "Send a new code" has a 60-second cooldown. Signed in = the backend set the httpOnly session cookie;
// we keep a copy of who you are (lib/session.ts).
// The same component is the member sign-in (/login) and the admin sign-in (/admin/login, password only).
//
// Looks: the split screen from components/ui/auth-ui.tsx, in day or night colours (the switch at the top).
// The form is on the left; on the right a 3D dial of rings (components/DialScene.tsx) follows along:
// drifting → settling on the code step → lined up once signed in, and it trembles on a wrong password or code.

import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import { saveSession, type SignedIn } from "@/lib/session";
import { useCountdown } from "@/lib/useSession";
import { useMediaQuery, useReducedMotion } from "@/lib/useReducedMotion";
import { useTheme } from "@/lib/theme";
import { AuthUI, Button, Input, Label, Notice, OtpInput, PasswordInput } from "./ui/auth-ui";
import { GoogleButton } from "./GoogleButton";
import { ThemeToggle } from "./ui/theme-toggle";
import { Logo } from "./ui";
import { WorkspaceHint } from "./WorkspaceHint";
import type { DialStage } from "./DialScene";

// three.js needs the browser, so the 3D scene loads after the page, in its own file.
const DialScene = dynamic(() => import("./DialScene"), { ssr: false });

// /auth/login answers either "signed in" or "now the code"; /auth/code always "check your email".
type CodeSent = { message: string; otp_required?: true; otp_expires_in_minutes: number };
type LoginResult = SignedIn | CodeSent;
type Method = "password" | "code";

const RESEND_SECONDS = 60; // OTP_RESEND_SECONDS on the backend

// Typed out under the 3D scene, one after another.
const QUOTES = {
  member: [
    "Your password or an emailed code: either one opens the door.",
    "Sign in with your work email. Snip finds your company from it.",
    "Every session ends on its own, so a forgotten tab stays safe.",
  ],
  admin: [
    "Invite your team, choose their roles, and see who has joined.",
    "The admin door only lets admins through, even with the right code.",
    "Admins always use both: the password opens the door, the code proves it's you.",
  ],
};

const linkStyle = "font-medium text-foreground underline-offset-4 hover:underline";

export function LoginFlow({ admin = false }: { admin?: boolean }) {
  const router = useRouter();
  const params = useSearchParams();
  const reduced = useReducedMotion();
  const wide = useMediaQuery("(min-width: 1024px)"); // the 3D panel only shows on wide screens (Tailwind's lg)
  const theme = useTheme();
  const [email, setEmail] = useState(params.get("email") ?? "");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [method, setMethod] = useState<Method>("password"); // how step 1 asks
  const [step, setStep] = useState<"start" | "code" | "done">("start");
  const [info, setInfo] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);
  const [resendIn, setResendIn] = useState(0);
  const [codeExpiresAt, setCodeExpiresAt] = useState<number>();
  const [shake, setShake] = useState(0); // +1 on every error: shakes the dial and the code boxes

  // Count down the "Send a new code" button.
  useEffect(() => {
    if (resendIn <= 0) return;
    const timer = setTimeout(() => setResendIn(resendIn - 1), 1000);
    return () => clearTimeout(timer);
  }, [resendIn]);

  async function run(work: () => Promise<void>) {
    setError(null);
    setLoading(true);
    try {
      await work();
    } catch (e) {
      setError(e as ApiError);
      setShake((n) => n + 1);
    } finally {
      setLoading(false);
    }
  }

  const codeSent = (result: CodeSent) => {
    setInfo(result.message);
    setStep("code");
    setCode("");
    setResendIn(RESEND_SECONDS);
    setCodeExpiresAt(Date.now() + result.otp_expires_in_minutes * 60_000);
  };

  const signedIn = async (result: SignedIn) => {
    if (admin && result.user.role !== "admin") {
      // Right person, wrong door: end the session the backend just started, and say so.
      await api("/auth/logout", { method: "POST" }).catch(() => undefined);
      throw new ApiError(403, "NOT_AN_ADMIN", "This account isn't an admin. Sign in on the member sign-in page instead.");
    }
    saveSession(result);
    // Let the dial line up for a moment, then go in.
    setStep("done");
    const next = result.user.role === "admin" && admin ? "/admin/users" : "/home";
    setTimeout(() => router.replace(next), reduced ? 200 : 1400);
  };

  const submitStart = (event: React.FormEvent) => {
    event.preventDefault();
    run(async () => {
      if (method === "code") {
        codeSent(await api<CodeSent>("/auth/code", { method: "POST", body: { email: email.trim() } }));
        return;
      }
      const result = await api<LoginResult>("/auth/login", { method: "POST", body: { email: email.trim(), password } });
      if ("user" in result) await signedIn(result);
      else codeSent(result);
    });
  };

  // Code-only sign-in and the admin's second step use different routes (and codes).
  const verifyPath = method === "code" ? "/auth/code/verify" : "/auth/login/verify";

  const submitCode = (event: React.FormEvent) => {
    event.preventDefault();
    run(async () => {
      await signedIn(await api<SignedIn>(verifyPath, { method: "POST", body: { email: email.trim(), otp: code } }));
    });
  };

  const resend = () =>
    run(async () => {
      const path = method === "code" ? "/auth/code" : "/auth/login/resend";
      codeSent(await api<CodeSent>(path, { method: "POST", body: { email: email.trim() } }));
    });

  const backToStart = () => {
    setStep("start");
    setError(null);
  };

  const switchMethod = (next: Method) => {
    setMethod(next);
    setError(null);
  };

  // A code that's locked, or a sign-in that timed out, must start again.
  const restart = !!error && ["CODE_LOCKED", "SIGN_IN_NOT_STARTED"].includes(error.error);
  const stage: DialStage = step === "done" ? "open" : step === "code" ? "unlocking" : "locked";

  return (
    <AuthUI
      dark={theme === "dark"}
      header={
        <div className="flex items-center justify-between gap-4">
          <div className="text-foreground">
            <Logo badge={admin ? "ADMIN" : undefined} />
          </div>
          <ThemeToggle />
        </div>
      }
      visual={wide && <DialScene stage={stage} shake={shake} theme={theme} />}
      quote={{ text: admin ? QUOTES.admin : QUOTES.member, author: "Snip" }}
    >
      {step === "start" ? (
        // ---------- Step 1: email, and a password (or ask for a code) ----------
        <StepView key={`start-${method}`}>
          <h1 className="text-3xl font-semibold tracking-tight">{admin ? "Admin sign in" : "Welcome back"}</h1>
          <p className="mt-2 text-sm text-muted-foreground">
            {admin
              ? "For company admins only. After your password we email you a code."
              : method === "code"
                ? "We'll email a 6-digit code to your work email."
                : "Sign in with your work email."}
          </p>

          <form onSubmit={submitStart} className="mt-10 space-y-5">
            {params.get("expired") && <Notice tone="warning">Your session ended. Sign in again.</Notice>}
            <div className="space-y-2">
              <Label htmlFor="email">{admin ? "Admin email" : "Work email"}</Label>
              <Input
                id="email"
                name="email"
                type="email"
                autoComplete="username"
                placeholder="you@company.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
              <WorkspaceHint email={email} />
            </div>
            {method === "password" && (
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <Label htmlFor="password">Password</Label>
                  <Link href="/forgot-password" className="text-sm text-muted-foreground transition-colors hover:text-foreground">
                    Forgot?
                  </Link>
                </div>
                <PasswordInput
                  id="password"
                  name="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </div>
            )}
            {error && <Notice>{error.message}</Notice>}
            <Button type="submit" size="lg" className="group w-full" loading={loading}>
              {method === "code" ? "Email me a code" : "Continue"}
              {!loading && <ArrowRight className="transition-transform group-hover:translate-x-0.5" aria-hidden="true" />}
            </Button>
            {!admin && (
              <button
                type="button"
                className="w-full text-center text-sm text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline"
                onClick={() => switchMethod(method === "code" ? "password" : "code")}
              >
                {method === "code" ? "Use your password instead" : "Email me a sign-in code instead"}
              </button>
            )}
          </form>

          {/* ---------- Or: Sign in with Google ---------- */}
          <div className="my-6 flex items-center gap-3 text-xs text-muted-foreground" role="separator">
            <span className="h-px flex-1 bg-border" />
            or
            <span className="h-px flex-1 bg-border" />
          </div>
          <GoogleButton
            door={admin ? "admin" : "member"}
            onError={(e) => {
              setError(e);
              setShake((n) => n + 1);
            }}
          />

          <div className="mt-10 space-y-2 text-sm text-muted-foreground">
            {admin ? (
              <p>
                Not an admin? <Link href="/login" className={linkStyle}>Member sign in</Link>
              </p>
            ) : (
              <>
                <p>
                  New to Snip? <Link href="/signup" className={linkStyle}>Create a company</Link>
                </p>
                <p>
                  Admin? <Link href="/admin/login" className={linkStyle}>Sign in to the console</Link>
                </p>
              </>
            )}
          </div>
          {!admin && (
            <p className="mt-6 text-xs leading-relaxed text-muted-foreground/80">
              First time here? Open the invite link your admin sent to your work email and set a password first.
            </p>
          )}
        </StepView>
      ) : step === "code" ? (
        // ---------- Step 2: the emailed code ----------
        <StepView key="code">
          <h1 className="text-3xl font-semibold tracking-tight">Check your email</h1>
          {info && (
            <p role="status" className="mt-2 text-sm leading-relaxed text-muted-foreground">
              {info}
            </p>
          )}

          <form onSubmit={submitCode} className="mt-10 space-y-5">
            <div className="space-y-2">
              <Label htmlFor="otp" className="sr-only">
                6-digit code
              </Label>
              <OtpInput
                id="otp"
                name="otp"
                value={code}
                onChange={(value) => {
                  setCode(value);
                  if (error && !restart) setError(null);
                }}
                invalid={!!error}
                shakeKey={shake}
                autoFocus
                required
              />
              <p className="pt-1 text-xs text-muted-foreground">
                {codeExpiresAt ? <ExpiresIn at={codeExpiresAt} /> : "The code works for 10 minutes."} You have 5 tries.
              </p>
            </div>
            {error && <Notice>{error.message}</Notice>}
            {restart ? (
              <Button type="button" size="lg" className="w-full" onClick={backToStart}>
                Start again
              </Button>
            ) : (
              <Button type="submit" size="lg" className="w-full" loading={loading} disabled={code.length !== 6}>
                Verify
              </Button>
            )}
          </form>

          <div className="mt-8 flex items-center justify-between text-sm">
            <button type="button" className="inline-flex items-center gap-1.5 text-muted-foreground transition-colors hover:text-foreground" onClick={backToStart}>
              <ArrowLeft className="size-4" aria-hidden="true" />
              Back
            </button>
            <button
              type="button"
              className="font-medium text-foreground underline-offset-4 hover:underline disabled:font-normal disabled:text-muted-foreground disabled:no-underline"
              onClick={resend}
              disabled={resendIn > 0 || loading}
            >
              {resendIn > 0 ? `Resend in ${resendIn}s` : "Send a new code"}
            </button>
          </div>
        </StepView>
      ) : (
        // ---------- Signed in: a moment while the dial lines up ----------
        <StepView key="done">
          <div className="flex size-12 items-center justify-center rounded-full bg-primary text-primary-foreground animate-in zoom-in-50 duration-500">
            <Check className="size-6" aria-hidden="true" />
          </div>
          <h1 className="mt-8 text-3xl font-semibold tracking-tight">You&apos;re in</h1>
          <p className="mt-2 text-sm text-muted-foreground" role="status">
            Taking you to {admin ? "the admin console" : "your home page"}…
          </p>
        </StepView>
      )}
    </AuthUI>
  );
}

/** Each step fades up when it appears. */
function StepView({ children }: { children: ReactNode }) {
  return <div className="animate-in fade-in slide-in-from-bottom-2 duration-700 ease-out">{children}</div>;
}

/** "Expires in 4:32." Its own component, so only this text redraws every second. */
function ExpiresIn({ at }: { at: number }) {
  const left = useCountdown(at);
  return <>{left === "0:00" ? "This code has expired. Send a new one." : `Expires in ${left}.`}</>;
}
