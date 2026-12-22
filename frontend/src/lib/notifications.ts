// In-app notifications (Phase 20, PRD FR-N1, N2): the types the API sends, and the unread count in the sidebar.
//   GET /notifications · POST /notifications/read-all · POST /notifications/{id}/read
//   GET /notifications/prefs · PUT /notifications/prefs
// Nothing is pushed live (FR-N5): the count loads when a page opens, and the Notifications page updates it.

import { api } from "./api";

export type Notice = {
  id: number;
  type: string;
  title: string;
  body: string;
  link: string | null;
  read: boolean;
  created_at: string;
};

export type Feed = { notifications: Notice[]; unread: number; next_before: number | null };

export type Pref = {
  event_type: string;
  label: string;
  in_app: boolean;
  email: boolean;
  locked: boolean;
  default?: { in_app: boolean; email: boolean };
};

export type Prefs = { prefs: Pref[]; always_on: Pref[] };

// The sidebar's badge listens for this; the Notifications page sends it after marking notices read.
const UNREAD_EVENT = "snip:unread";

export function announceUnread(count: number) {
  window.dispatchEvent(new CustomEvent<number>(UNREAD_EVENT, { detail: count }));
}

export function onUnread(handler: (count: number) => void): () => void {
  const listener = (e: Event) => handler((e as CustomEvent<number>).detail);
  window.addEventListener(UNREAD_EVENT, listener);
  return () => window.removeEventListener(UNREAD_EVENT, listener);
}

/** How many unread notices I have: one small request (limit=1), made when a page opens. */
export async function unreadCount(): Promise<number> {
  return (await api<Feed>("/notifications?limit=1", { auth: true })).unread;
}
