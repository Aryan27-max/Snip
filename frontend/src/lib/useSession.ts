"use client";

// Guards a logged-in page:
//   const session = useSession({ adminOnly: true });            admins only
//   const session = useSession({ roles: ["admin", "maintainer"] });   only these roles
//   if (!session) return <PageLoading />;
// No session (or an expired one) → off to /login. The wrong role → off to /home.
// Also sends the person to /login the moment their 2-minute token runs out.

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { KEY, SESSION_EVENT, type Role, type Session } from "./session";

// sessionStorage only exists in the browser. useSyncExternalStore reads it there,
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
  const raw = useSyncExternalStore(subscribe, () => sessionStorage.getItem(KEY), () => undefined);
  const session = useMemo(() => (raw ? (JSON.parse(raw) as Session) : null), [raw]);
  const allowed = adminOnly ? ["admin"] : roles; // undefined → every role
  const allowedKey = allowed?.join(",") ?? ""; // a string, so the effect below doesn't rerun on every render
  const wrongRole = !!session && !!allowed && !allowed.includes(session.user.role);

  useEffect(() => {
    if (raw === undefined) return; // still on the server render
    if (!session) {
      router.replace("/login");
      return;
    }
    if (wrongRole) {
      router.replace("/home");
      return;
    }
    // Leave when the token runs out (straight away if it already has).
    const timer = setTimeout(() => router.replace("/login?expired=1"), Math.max(0, session.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [raw, session, wrongRole, allowedKey, router]);

  if (!session || wrongRole) return null;
  return session;
}

/** "1:42": time left on the token, updated every second. */
export function useCountdown(expiresAt: number | undefined): string {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  if (!expiresAt) return "";
  const seconds = Math.max(0, Math.floor((expiresAt - now) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
