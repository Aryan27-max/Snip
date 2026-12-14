"use client";

// Sign in, in two steps (design pages 2 and 7):
//   1. company email + password → POST /auth/login         (a 6-digit code is emailed)
//   2. the code                 → POST /auth/login/verify  (gives the JWT)
//   "Send a new code"           → POST /auth/login/resend  (60-second cooldown)
// Or "Continue with Google" (GoogleButton.tsx), which skips both steps: Google checks who you are.
// The same component is the member sign-in (/login) and the admin sign-in (/admin/login).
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
import { saveSession, type User } from "@/lib/session";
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

type LoginStarted = { message: string; otp_expires_in_minutes: number };
type Verified = { message: string; access_token: string; expires_in_minutes: number; user: User };

const RESEND_SECONDS = 60; // OTP_RESEND_SECONDS on the backend

// Typed out under the 3D scene, one after another.
const QUOTES = {
  member: [
    "Your password opens the door. The emailed code proves it's you.",
    "Sign in with your company email. Snip finds your workspace from it.",
    "Every session ends on its own, so a forgotten tab stays safe.",
  ],
  admin: [
    "Invite your team, choose their roles, and see who has joined.",
    "The admin door only lets admins through, even with the right code.",
    "Your password opens the door. The emailed code proves it's you.",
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
  const [step, setStep] = useState<"password" | "code" | "done">("password");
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

  const codeSent = (result: LoginStarted) => {
    setInfo(result.message);
    setStep("code");
    setCode("");
    setResendIn(RESEND_SECONDS);
    setCodeExpiresAt(Date.now() + result.otp_expires_in_minutes * 60_000);
  };

  const submitPassword = (event: React.FormEvent) => {
    event.preventDefault();
    run(async () => {
      codeSent(await api<LoginStarted>("/auth/login", { method: "POST", body: { email: email.trim(), password } }));
    });
  };

  const submitCode = (event: React.FormEvent) => {
    event.preventDefault();
    run(async () => {
      const result = await api<Verified>("/auth/login/verify", { method: "POST", body: { email: email.trim(), otp: code } });
      if (admin && result.user.role !== "admin") {
        // The token is fine, but this door is for admins. Don't keep it.
        throw new ApiError(403, "NOT_AN_ADMIN", "This account isn't an admin. Sign in on the member sign-in page instead.");
      }
      saveSession(result.access_token, result.user, result.expires_in_minutes);
      // Let the dial line up for a moment, then go in.
      setStep("done");
      const next = result.user.role === "admin" && admin ? "/admin/users" : "/home";
      setTimeout(() => router.replace(next), reduced ? 200 : 1400);
    });
  };

  const resend = () =>
    run(async () => {
      codeSent(await api<LoginStarted>("/auth/login/resend", { method: "POST", body: { email: email.trim() } }));
    });

  const backToPassword = () => {
    setStep("password");
    setError(null);
  };

  // A login that timed out or used up its tries must start again from the password.
  const restart = !!error && ["OTP_EXPIRED", "OTP_TOO_MANY_ATTEMPTS", "OTP_NOT_REQUESTED"].includes(error.error);
  const notActive = error?.error === "ACCOUNT_NOT_ACTIVE";
  const stage: DialStage = step === "done" ? "open" : step === "code" && !notActive ? "unlocking" : "locked";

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
      {notActive ? (
        // ---------- "Your account isn't active yet" (like design page 8) ----------
        <StepView key="not-active">
          <h1 className="text-3xl font-semibold tracking-tight">Not active yet</h1>
          <p className="mt-3 text-sm leading-relaxed text-muted-foreground">
            {email} has been invited but hasn&apos;t set a password. Open the invite link we emailed to your personal
            email to activate it.
          </p>
          <p className="mt-3 text-sm leading-relaxed text-muted-foreground">
            Link expired? Ask your workspace admin to resend your invite. It replaces the old link.
          </p>
          <Button variant="outline" size="lg" className="mt-10 w-full" onClick={() => setError(null)}>
            <ArrowLeft aria-hidden="true" />
            Back to sign in
          </Button>
        </StepView>
      ) : step === "password" ? (
        // ---------- Step 1: email and password ----------
        <StepView key="password">
          <h1 className="text-3xl font-semibold tracking-tight">{admin ? "Admin sign in" : "Welcome back"}</h1>
          <p className="mt-2 text-sm text-muted-foreground">
            {admin ? "For workspace admins only." : "Sign in with your company email."}
          </p>

          <form onSubmit={submitPassword} className="mt-10 space-y-5">
            {params.get("expired") && <Notice tone="warning">Your session ended. Sign in again.</Notice>}
            <div className="space-y-2">
              <Label htmlFor="email">{admin ? "Admin email" : "Company email"}</Label>
              <Input
                id="email"
                name="email"
                type="email"
                autoComplete="username"
                placeholder="ab1234@acme.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
              <WorkspaceHint email={email} />
            </div>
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
            {error && <Notice>{error.message}</Notice>}
            <Button type="submit" size="lg" className="group w-full" loading={loading}>
              Continue
              {!loading && <ArrowRight className="transition-transform group-hover:translate-x-0.5" aria-hidden="true" />}
            </Button>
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
                  New to Snip? <Link href="/signup" className={linkStyle}>Create a workspace</Link>
                </p>
                <p>
                  Admin? <Link href="/admin/login" className={linkStyle}>Sign in to the console</Link>
                </p>
              </>
            )}
          </div>
          {!admin && (
            <p className="mt-6 text-xs leading-relaxed text-muted-foreground/80">
              First time here? Open the invite link your admin sent to your personal email and set a password first.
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
                {codeExpiresAt ? <ExpiresIn at={codeExpiresAt} /> : "The code works for 5 minutes."} You have 5 tries.
              </p>
            </div>
            {error && <Notice>{error.message}</Notice>}
            {restart ? (
              <Button type="button" size="lg" className="w-full" onClick={backToPassword}>
                Start again
              </Button>
            ) : (
              <Button type="submit" size="lg" className="w-full" loading={loading} disabled={code.length !== 6}>
                Verify
              </Button>
            )}
          </form>

          <div className="mt-8 flex items-center justify-between text-sm">
            <button type="button" className="inline-flex items-center gap-1.5 text-muted-foreground transition-colors hover:text-foreground" onClick={backToPassword}>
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
