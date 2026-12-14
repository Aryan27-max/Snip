// Rules and words shared by several screens. The password and domain rules copy
// routes/validators.py on the backend, so the page can show them live as you type.
// The backend still checks everything again: these are only for a friendlier form.

import type { Role } from "./session";

export function passwordChecks(password: string, confirm: string) {
  return [
    { label: "8 to 64 characters", ok: password.length >= 8 && password.length <= 64 },
    { label: "Upper and lower case letters", ok: /[A-Z]/.test(password) && /[a-z]/.test(password) },
    { label: "At least one number", ok: /[0-9]/.test(password) },
    { label: "At least one symbol (! @ # …)", ok: /[^A-Za-z0-9]/.test(password) },
    { label: "Both passwords match", ok: password.length > 0 && password === confirm },
  ];
}

export function passwordStrength(password: string): { label: string; score: number } {
  const passed = passwordChecks(password, password).slice(0, 4).filter((c) => c.ok).length;
  if (!password) return { label: "", score: 0 };
  if (passed <= 2) return { label: "Weak", score: 1 };
  if (passed === 3) return { label: "Fair", score: 2 };
  return { label: "Strong", score: 3 };
}

export const DOMAIN_RE = /^[a-z0-9-]+(\.[a-z0-9-]+)+$/;
export const USERNAME_RE = /^[a-z0-9._]{3,30}$/;

export const ROLE_INFO: Record<Role, { title: string; text: string }> = {
  admin: { title: "Admin", text: "Runs the workspace: invites people and opens every area, including the admin console." },
  maintainer: { title: "Maintainer", text: "Opens the maintainer, user and viewer areas. Can't invite people." },
  user: { title: "User", text: "Opens the user and viewer areas." },
  viewer: { title: "Viewer", text: "Read-only: opens the viewer area only." },
};

/** "in 41 h", "in 12 min" or "expired". */
export function timeLeft(iso: string | null): string {
  if (!iso) return "expired";
  const ms = new Date(iso).getTime() - Date.now();
  if (ms <= 0) return "expired";
  const minutes = Math.floor(ms / 60_000);
  if (minutes >= 120) return `in ${Math.floor(minutes / 60)} h`;
  return `in ${Math.max(1, minutes)} min`;
}

export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}
