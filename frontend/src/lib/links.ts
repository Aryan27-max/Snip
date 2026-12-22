// Short links: the shapes the /links API sends back (routes/links/links.py) and the same input rules as
// services/links/links.py, so the form can say what's wrong before sending. The backend checks everything again.

import type { WorkspaceRole } from "./workspaces";

export type Owner = { id: number; full_name: string; status: "active" | "invited" | "disabled"; you: boolean };

export type LinkRow = {
  id: number;
  code: string;
  short_url: string;
  destination: string;
  title: string | null;
  tags: string[];
  owner: Owner;
  workspace: { id: number; name: string; archived: boolean };
  created_at: string;
  updated_at: string | null;
  updated_by: string | null;
  deleted_at: string | null;
  deleted_by: string | null;
  erase_at: string | null;
  my_role: WorkspaceRole | null;
  can_edit: boolean;
  can_restore: boolean;
  can_change_owner: boolean;
  can_share: boolean; // Option B: the workspace's coordinators any link, its members their own (Phase 10)
  clicks_30d?: number; // people, not bots; on lists and the link page
};

export type LinkEvent = {
  action: "created" | "edited" | "owner_changed" | "trashed" | "restored" | "shared" | "unshared";
  detail: Record<string, unknown>;
  at: string;
  by: string | null;
};

// One link shared with one Viewer until a date (PRD Option B, routes/links/link_sharing.py).
export type Share = {
  user: { id: number; full_name: string | null; email: string | null };
  shared_by: string | null;
  shared_at: string;
  expires_at: string;
  expired: boolean;
};

export type LinkDetail = LinkRow & {
  history: LinkEvent[];
  history_visible: boolean;
  visible_to: { workspace: string; people: number } | null; // null: you see it through a share
  access: "workspace" | "share";
  shares: Share[]; // owner and coordinators: all; a Viewer with a share: their own
  alerts: { at: string; limit: number }[]; // the workspace's coordinators: limit alerts of the last day
  clicks_30d: number;
};

// GET /links/{id}/stats (services/links/stats.py). Bots are left out of every count but `bots`.
export type Stats = {
  days: number;
  time_zone: string;
  from: string;
  clicks: number;
  unique_visitors: number;
  bots: number;
  top_source: string | null;
  per_day: { day: string; clicks: number }[];
  sources: { name: string; clicks: number }[];
  devices: { name: string; clicks: number }[];
  countries: { name: string; clicks: number }[];
};

export type ShareCandidate = {
  id: number;
  full_name: string;
  email: string;
  role: string;
  selectable: boolean;
  reason: string | null; // why not, e.g. "Viewer · invite not accepted yet"
  shared_until: string | null;
};

export type SharedWithMe = {
  link: { id: number; code: string; short_url: string; title: string | null; destination: string; workspace: string | null; owner: string | null };
  shared_by: string | null;
  shared_at: string;
  expires_at: string;
  clicks_30d: number;
};

// POST /links/{id}/test-redirect (routes/links/link_qr.py): each step with the milliseconds since the start.
// ok: true it worked · false a visitor would hit a problem here · null a note.
export type RedirectTrace = {
  short_url: string;
  redirect_mode: "redis" | "postgres";
  rate_limit_backend: "redis" | "postgres";
  steps: { kind: "request" | "rate_limit" | "lookup" | "redirect" | "click" | "destination"; ok: boolean | null; ms: number; text: string }[];
};

export type LimitAlert = { link_id: number; code: string; short_url: string; title: string | null; at: string; limit: number };

// The browser's time zone (e.g. "Asia/Kolkata"), so stats count days the way the reader lives them.
export function timeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

// A CSV file is a plain link to the API (through the /api proxy): the session cookie goes with it.
export function fileUrl(path: string, params: Record<string, string | number | null | undefined> = {}): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value !== null && value !== undefined && value !== "") query.set(key, String(value));
  const text = query.toString();
  return `/api${path}${text ? `?${text}` : ""}`;
}

export const formatCount = (n: number) => n.toLocaleString("en-IN");

export type LinkList = {
  links: LinkRow[];
  counts: { all: number; mine: number; owner_disabled: number; trash: number };
  trash_days: number;
  short_base: string; // SHORT_LINK_BASE_URL, e.g. "http://localhost:8000"
};

export const ALIAS_MIN = 4; // members; coordinators may use 1-3 (in workspaces they coordinate)
export const ALIAS_MAX = 40;
export const TITLE_MAX = 200;
const ALIAS_SHAPE = /^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$/;

/** What's wrong with a typed alias, or null. (Reserved words and "taken" come from the server's check.) */
export function aliasProblem(alias: string, shortAllowed: boolean): string | null {
  const value = alias.trim();
  if (!value) return null;
  if (value.length > ALIAS_MAX || !ALIAS_SHAPE.test(value)) return "Letters, numbers and hyphens (not at the start or end).";
  if (value.length < ALIAS_MIN && !shortAllowed) return `At least ${ALIAS_MIN} characters. Shorter ones are for coordinators.`;
  return null;
}

/** What's wrong with a destination, or null. */
export function destinationProblem(url: string): string | null {
  const value = url.trim();
  if (!value) return null;
  if (!/^https?:\/\//i.test(value)) return "Start with https:// or http://";
  try {
    const parsed = new URL(value);
    if (parsed.username || parsed.password) return "Addresses with a user name or password aren't allowed.";
  } catch {
    return "That isn't a valid web address.";
  }
  return null;
}

/** "Diwali, social media" → ["diwali", "social-media"] (the server tidies the same way). */
export function parseTags(text: string): string[] {
  return [...new Set(text.split(",").map((t) => t.trim().toLowerCase().split(/\s+/).join("-")).filter(Boolean))];
}

/** "https://acme.in/sale?x=1" → "acme.in/sale?x=1", for tight table cells. */
export function bare(url: string): string {
  return url.replace(/^https?:\/\//i, "");
}

/** Days until a link in Trash is erased. */
export function daysLeft(eraseAt: string | null): number {
  if (!eraseAt) return 0;
  return Math.max(0, Math.ceil((new Date(eraseAt).getTime() - Date.now()) / 86_400_000));
}
