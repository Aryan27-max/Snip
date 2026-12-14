// The logged-in session lives in sessionStorage: it's gone when the tab closes.
// The JWT itself only lasts 2 minutes (TOKEN_MINUTES on the backend), so we also
// remember when it expires and send the person back to sign in after that.

export type Role = "admin" | "maintainer" | "user" | "viewer";

export type User = {
  id: number;
  full_name: string;
  username: string;
  personal_email: string;
  company_email: string | null;
  role: Role;
  company: string;
  tenant_id: string;
  is_active: boolean;
};

export type SignInMethod = "code" | "google"; // password + emailed code, or Sign in with Google

export type Session = {
  token: string;
  user: User;
  expiresAt: number; // milliseconds since 1970, like Date.now()
  via?: SignInMethod;
};

export const KEY = "alpha-auth-session";
// Fired when this tab saves or clears the session, so pages using useSession() notice at once.
export const SESSION_EVENT = "alpha-auth-session-changed";

export function saveSession(token: string, user: User, expiresInMinutes: number, via: SignInMethod = "code"): Session {
  const session = { token, user, expiresAt: Date.now() + expiresInMinutes * 60_000, via };
  sessionStorage.setItem(KEY, JSON.stringify(session));
  window.dispatchEvent(new Event(SESSION_EVENT));
  return session;
}

/** The current session, or null if there isn't one or its token has expired. */
export function getSession(): Session | null {
  const raw = sessionStorage.getItem(KEY);
  if (!raw) return null;
  const session = JSON.parse(raw) as Session;
  if (Date.now() >= session.expiresAt) {
    clearSession();
    return null;
  }
  return session;
}

export function clearSession() {
  sessionStorage.removeItem(KEY);
  window.dispatchEvent(new Event(SESSION_EVENT));
}
