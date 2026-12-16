"use client";

// /login/google: Google sends the browser here after the account picker (GOOGLE_REDIRECT_URI on the backend).
//
//   /login/google?code=4/0AVG...&state=Xy3...   → POST /api/auth/google/callback { code, state }
//   /login/google?error=access_denied&state=... → the person pressed Cancel at Google
//
// The backend checks state against its cookie, swaps the code for Google's ID token, checks that,
// and finds the Snip user. Then either:
//   signed in (the backend set the session cookie), like a password sign-in, or
//   for admins, an emailed code first → POST /api/auth/login/verify { email, otp, step: "google" }
// Looks: the sign-in screen's split layout; the dial settles while we wait and lines up once signed in.

import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { ArrowLeft, Check } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import { googleDoor, type Door } from "@/lib/google";
import { saveSession, type SignedIn } from "@/lib/session";
import { useMediaQuery, useReducedMotion } from "@/lib/useReducedMotion";
import { useTheme } from "@/lib/theme";
import { AuthUI, Button, Label, Notice, OtpInput } from "./ui/auth-ui";
import { ThemeToggle } from "./ui/theme-toggle";
import { Logo } from "./ui";
import { GoogleButton } from "./GoogleButton";
import type { DialStage } from "./DialScene";

const DialScene = dynamic(() => import("./DialScene"), { ssr: false });

// Signed in, or (admins) "now type the code we emailed".
type CodeNeeded = { message: string; otp_required: true; email: string };
type CallbackResult = SignedIn | CodeNeeded;

// What Google may put in ?error= (the rest are rare setup problems).
const GOOGLE_ERRORS: Record<string, string> = {
  access_denied: "You cancelled the Google sign-in.",
  interaction_required: "Google needs you to sign in again.",
};

export function GoogleCallback() {
  const router = useRouter();
  const params = useSearchParams();
  const reduced = useReducedMotion();
  const wide = useMediaQuery("(min-width: 1024px)");
  const theme = useTheme();
  const [door, setDoor] = useState<Door>("member");
  const [status, setStatus] = useState<"working" | "code" | "done" | "failed">("working");
  const [codeNeeded, setCodeNeeded] = useState<CodeNeeded | null>(null);
  const [code, setCode] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [shake, setShake] = useState(0);
  const started = useRef(false); // React runs effects twice in development; a Google code works only once

  useEffect(() => {
    if (started.current) return;
    started.current = true;

    const fail = (e: ApiError) => {
      setError(e);
      setStatus("failed");
      setShake((n) => n + 1);
    };

    const usedDoor = googleDoor();
    setDoor(usedDoor);
    const code = params.get("code");
    const state = params.get("state");
    const googleError = params.get("error");

    if (googleError) {
      return fail(new ApiError(400, "GOOGLE_" + googleError.toUpperCase(), GOOGLE_ERRORS[googleError] ?? `Google said: ${googleError}.`));
    }
    if (!code || !state) {
      return fail(new ApiError(400, "NOTHING_TO_FINISH", "There's no Google sign-in to finish here. Start from the sign-in page."));
    }

    // 1. Hand Google's one-time code to our backend (the browser sends the snip_google_login cookie along).
    api<CallbackResult>("/auth/google/callback", { method: "POST", body: { code, state } })
      .then(async (result) => {
        if ("otp_required" in result) {
          // 2a. An admin: Google was step one, now the emailed code.
          setCodeNeeded(result);
          setStatus("code");
          return;
        }
        await finish(result, usedDoor);
      })
      .catch(fail);
    // finish is the same for the whole page; it's left out of the list on purpose
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);

  // 2b/3. Signed in. The admin door only lets admins in, as with a password.
  async function finish(result: SignedIn, usedDoor: Door) {
    if (usedDoor === "admin" && result.user.role !== "admin") {
      await api("/auth/logout", { method: "POST" }).catch(() => undefined); // end the session the backend just started
      throw new ApiError(403, "NOT_AN_ADMIN", "This account isn't an admin. Use the member sign-in instead.");
    }
    saveSession(result);
    setStatus("done");
    const next = usedDoor === "admin" ? "/admin/users" : "/home";
    setTimeout(() => router.replace(next), reduced ? 200 : 1400);
  }

  async function submitCode(event: React.FormEvent) {
    event.preventDefault();
    if (!codeNeeded) return;
    setError(null);
    setLoading(true);
    try {
      const body = { email: codeNeeded.email, otp: code, step: "google" };
      await finish(await api<SignedIn>("/auth/login/verify", { method: "POST", body }), door);
    } catch (e) {
      setError(e as ApiError);
      setShake((n) => n + 1);
      if ((e as ApiError).error === "CODE_LOCKED") setStatus("failed"); // start again with Google
    } finally {
      setLoading(false);
    }
  }

  const stage: DialStage = status === "done" ? "open" : status === "working" || status === "code" ? "unlocking" : "locked";
  const signInPage = door === "admin" ? "/admin/login" : "/login";

  return (
    <AuthUI
      dark={theme === "dark"}
      header={
        <div className="flex items-center justify-between gap-4">
          <div className="text-foreground">
            <Logo badge={door === "admin" ? "ADMIN" : undefined} />
          </div>
          <ThemeToggle />
        </div>
      }
      visual={wide && <DialScene stage={stage} shake={shake} theme={theme} />}
      quote={{ text: ["Google confirms it's you. Snip lets you in."], author: "Snip" }}
    >
      <div key={status} className="animate-in fade-in slide-in-from-bottom-2 duration-700 ease-out">
        {status === "working" && (
          <>
            <h1 className="text-3xl font-semibold tracking-tight">Signing you in</h1>
            <p className="mt-2 text-sm text-muted-foreground" role="status">
              Checking your Google account with Snip…
            </p>
          </>
        )}

        {status === "code" && codeNeeded && (
          <>
            <h1 className="text-3xl font-semibold tracking-tight">One more step</h1>
            <p className="mt-2 text-sm leading-relaxed text-muted-foreground" role="status">
              {codeNeeded.message} Admins always sign in with two steps.
            </p>
            <form onSubmit={submitCode} className="mt-10 space-y-5">
              <Label htmlFor="otp" className="sr-only">
                6-digit code
              </Label>
              <OtpInput id="otp" name="otp" value={code} onChange={setCode} invalid={!!error} shakeKey={shake} autoFocus required />
              {error && <Notice>{error.message}</Notice>}
              <Button type="submit" size="lg" className="w-full" loading={loading} disabled={code.length !== 6}>
                Verify
              </Button>
            </form>
          </>
        )}

        {status === "done" && (
          <>
            <div className="flex size-12 items-center justify-center rounded-full bg-primary text-primary-foreground animate-in zoom-in-50 duration-500">
              <Check className="size-6" aria-hidden="true" />
            </div>
            <h1 className="mt-8 text-3xl font-semibold tracking-tight">You&apos;re in</h1>
            <p className="mt-2 text-sm text-muted-foreground" role="status">
              Taking you to {door === "admin" ? "the admin console" : "your home page"}…
            </p>
          </>
        )}

        {status === "failed" && error && (
          <>
            <h1 className="text-3xl font-semibold tracking-tight">Couldn&apos;t sign in with Google</h1>
            <div className="mt-6">
              <Notice>{error.message}</Notice>
            </div>
            <div className="mt-10 space-y-3">
              <GoogleButton door={door} onError={(e) => { setError(e); setShake((n) => n + 1); }} />
              <Button asChild variant="ghost" size="lg" className="w-full">
                <Link href={signInPage}>
                  <ArrowLeft aria-hidden="true" />
                  Back to sign in
                </Link>
              </Button>
            </div>
          </>
        )}
      </div>
    </AuthUI>
  );
}
