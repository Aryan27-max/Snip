// Who is signed in, as far as the pages need to know.
//
// The real proof of sign-in is the httpOnly snip_session cookie (backend: services/auth/sessions.py).
// Page JavaScript can't read it, so a script slipped into a page can't steal it, and the browser
// sends it with every /api call by itself.
//
// This file keeps a COPY of who you are and when the session ends, in localStorage, so pages can
// draw at once and every tab agrees (signing out in one tab signs out the others). It's no key to
// anything: the backend checks the cookie on every call, and when it says the session has ended,
// api.ts clears this copy and useSession() sends you to sign in.

export type Role = "admin" | "coordinator" | "member" | "viewer";
const KNOWN_ROLES: readonly string[] = ["admin", "coordinator", "member", "viewer"];

export type User = {
  id: number;
  full_name: string;
  email: string; // the work email: sign-in, codes and links all use it
  role: Role;
  company: string;
  tenant_id: string;
  is_active: boolean;
  system_health?: boolean; // may see System health (Phase 22): admins of the company that runs Snip
};

// How they proved who they are (sessions.signed_in_with on the backend).
export type SignInMethod = "password" | "code" | "password+code" | "google" | "google+code" | "signup" | "invite";

export type SessionInfo = { signed_in_with: SignInMethod; expires_at: string; idle_minutes: number };

// What every sign-in route answers with (and GET /auth/me).
export type SignedIn = { message: string; user: User; session: SessionInfo };

export type Session = {
  user: User;
  expiresAt: number; // milliseconds since 1970, like Date.now(): the session's hard end
  via: SignInMethod;
};

export const KEY = "snip-session";
// Fired when this tab saves or clears the session, so pages using useSession() notice at once.
// (Other tabs hear about it through the browser's "storage" event.)
export const SESSION_EVENT = "snip-session-changed";

export function saveSession({ user, session }: { user: User; session: SessionInfo }): Session {
  const saved: Session = { user, expiresAt: Date.parse(session.expires_at), via: session.signed_in_with };
  localStorage.setItem(KEY, JSON.stringify(saved));
  window.dispatchEvent(new Event(SESSION_EVENT));
  return saved;
}

/** The saved copy, or null if there isn't one or it has run out. */
export function getSession(): Session | null {
  const raw = localStorage.getItem(KEY);
  if (!raw) return null;
  const session = JSON.parse(raw) as Session;
  if (Date.now() >= session.expiresAt || !KNOWN_ROLES.includes(session.user?.role)) {
    clearSession();
    return null;
  }
  return session;
}

export function clearSession() {
  localStorage.removeItem(KEY);
  window.dispatchEvent(new Event(SESSION_EVENT));
}

/** The snip_csrf cookie's value (readable on purpose). api.ts sends it back as X-CSRF-Token. */
export function csrfToken(): string {
  const match = document.cookie.match(/(?:^|;\s*)snip_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

/** "with your password and an emailed code", for the home page. */
export function describeSignIn(via: SignInMethod): string {
  return {
    password: "with your password",
    code: "with an emailed code",
    "password+code": "with your password and an emailed code",
    google: "with Google",
    "google+code": "with Google and an emailed code",
    signup: "by confirming your email",
    invite: "by opening your invite link",
  }[via];
}
