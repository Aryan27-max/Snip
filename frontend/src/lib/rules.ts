// Rules and words shared by several screens. The password and domain rules copy
// services/auth/passwords.py and routes/validators.py on the backend, so the page can show them live as you type.
// The backend still checks everything again: these are only for a friendlier form.

import type { Role } from "./session";

// Password rules (backend: services/auth/passwords.py, following NIST SP 800-63B): long beats complicated.
// The page checks length, "not about you" and the match as you type. Whether it's a common or
// leaked password only the backend checks, when you save.
export const PASSWORD_MIN = 12;
export const PASSWORD_MAX = 128;

/** Bits of who you are (4+ letters) that can't be in the password: "priya", "raman", "acme". */
export function personalParts(...values: (string | undefined)[]): string[] {
  return values
    .flatMap((value) => (value ?? "").toLowerCase().split(/[^a-z]+/))
    .filter((part) => part.length >= 4);
}

export function passwordChecks(password: string, confirm: string, personal: string[] = []) {
  const lowered = password.toLowerCase();
  return [
    { label: `${PASSWORD_MIN} to ${PASSWORD_MAX} characters (a few words work well)`, ok: password.length >= PASSWORD_MIN && password.length <= PASSWORD_MAX },
    { label: "Not your name, email or company", ok: password.length > 0 && !personal.some((part) => lowered.includes(part)) },
    { label: "Both passwords match", ok: password.length > 0 && password === confirm },
  ];
}

/** A rough meter: length does most of the work, a mix of kinds of characters helps. */
export function passwordStrength(password: string): { label: string; score: number } {
  if (!password) return { label: "", score: 0 };
  const kinds = [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].filter((re) => re.test(password)).length;
  if (password.length < PASSWORD_MIN) return { label: "Too short", score: 1 };
  if (password.length >= 16 || kinds >= 3) return { label: "Strong", score: 3 };
  return { label: "Fair", score: 2 };
}

export const DOMAIN_RE = /^[a-z0-9-]+(\.[a-z0-9-]+)+$/;

// Free email providers can't start a company (PRD FR-T2). A copy of services/org/public_domains.py:
// tests/auth/test_signup.py fails if the two lists differ.
export const PUBLIC_EMAIL_DOMAINS: readonly string[] = [
  "126.com",
  "163.com",
  "aol.com",
  "fastmail.com",
  "gmail.com",
  "gmx.com",
  "gmx.net",
  "googlemail.com",
  "hey.com",
  "hotmail.co.in",
  "hotmail.com",
  "icloud.com",
  "indiatimes.com",
  "live.com",
  "live.in",
  "mac.com",
  "mail.com",
  "me.com",
  "msn.com",
  "outlook.com",
  "outlook.in",
  "pm.me",
  "proton.me",
  "protonmail.com",
  "qq.com",
  "rediff.com",
  "rediffmail.com",
  "rocketmail.com",
  "sify.com",
  "tuta.io",
  "tutanota.com",
  "yahoo.co.in",
  "yahoo.com",
  "yahoo.in",
  "yandex.com",
  "yandex.ru",
  "ymail.com",
  "zoho.com",
  "zohomail.com",
  "zohomail.in",
];

/** "riya@Acme.in" → "acme.in" */
export function emailDomain(email: string): string {
  return email.trim().toLowerCase().split("@").pop() ?? "";
}

export function isPublicDomain(domain: string): boolean {
  return PUBLIC_EMAIL_DOMAINS.includes(domain.trim().toLowerCase());
}

export const ROLE_INFO: Record<Role, { title: string; text: string }> = {
  admin: { title: "Admin", text: "Runs the company: invites, disables and re-enables people from the admin console." },
  coordinator: { title: "Coordinator", text: "Team lead: creates workspaces, adds people, manages every link in them." },
  member: { title: "Member", text: "Creates links; edits and deletes only their own." },
  viewer: { title: "Viewer", text: "Read-only: sees links and stats, exports CSV. Changes nothing." },
};

/** "in 41 h", "in 12 min" or "expired". */
export function timeLeft(iso: string | null): string {
  if (!iso) return "expired";
  const ms = new Date(iso).getTime() - Date.now();
  if (ms <= 0) return "expired";
  const minutes = Math.floor(ms / 60_000);
  if (minutes >= 48 * 60) return `in ${Math.floor(minutes / (24 * 60))} days`; // a 7-day invite: "in 6 days"
  if (minutes >= 120) return `in ${Math.floor(minutes / 60)} h`;
  return `in ${Math.max(1, minutes)} min`;
}

export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

// ---------- Invite links ----------
// "Link expires after" on the invite form. The backend accepts exactly these (routes/org/invites.py).
export type ExpiryHours = 24 | 48 | 168;
export const EXPIRY_CHOICES: { hours: ExpiryHours; label: string }[] = [
  { hours: 24, label: "24 hours" },
  { hours: 48, label: "48 hours" },
  { hours: 168, label: "7 days" },
];
export const NOTE_MAX = 300; // the invite note's limit
