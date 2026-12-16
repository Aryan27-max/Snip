"use client";

// Guards a logged-in page:
//   const session = useSession({ adminOnly: true });            admins only
//   const session = useSession({ roles: rolesFor("use_snip_cloud") });   only these roles
//   if (!session) return <PageLoading />;
// No saved copy of the session? Ask the backend (GET /auth/me): the cookie may still be good, say in
// a tab opened later. No session at all → off to /login. The wrong role → off to /home.
// Also sends the person to /login the moment the session's hard end (SESSION_HOURS) arrives.

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { api } from "./api";
import { KEY, SESSION_EVENT, saveSession, type Role, type Session, type SignedIn } from "./session";

// localStorage only exists in the browser. useSyncExternalStore reads it there,
// and gives `undefined` ("not known yet") during the server render.
function subscribe(onChange: () => void) {
  window.addEventListener(SESSION_EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(SESSION_EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

export function useSession({ adminOnly = false, roles }: { adminOnly?: boolean; roles?: Role[] } = {}): Session | null {
  const router = useRouter();
  const raw = useSyncExternalStore(subscribe, () => localStorage.getItem(KEY), () => undefined);
  const session = useMemo(() => (raw ? (JSON.parse(raw) as Session) : null), [raw]);
  const allowed = adminOnly ? ["admin"] : roles; // undefined → every role
  const allowedKey = allowed?.join(",") ?? ""; // a string, so the effect below doesn't rerun on every render
  const wrongRole = !!session && !!allowed && !allowed.includes(session.user.role);

  useEffect(() => {
    if (raw === undefined) return; // still on the server render
    if (!session) {
      let cancelled = false;
      api<SignedIn>("/auth/me", { auth: true })
        .then((result) => !cancelled && saveSession(result)) // the cookie was still good: carry on
        .catch(() => !cancelled && router.replace("/login"));
      return () => {
        cancelled = true;
      };
    }
    if (wrongRole) {
      router.replace("/home");
      return;
    }
    // Leave when the session's hard end arrives (straight away if it already has).
    const timer = setTimeout(() => router.replace("/login?expired=1"), Math.max(0, session.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [raw, session, wrongRole, allowedKey, router]);

  if (!session || wrongRole) return null;
  return session;
}

/** "1:42", or "11:59:42" over an hour: time left, updated every second. */
export function useCountdown(expiresAt: number | undefined): string {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  if (!expiresAt) return "";
  const seconds = Math.max(0, Math.floor((expiresAt - now) / 1000));
  const pad = (n: number) => String(n).padStart(2, "0");
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours ? `${hours}:${pad(minutes)}:${pad(seconds % 60)}` : `${minutes}:${pad(seconds % 60)}`;
}
