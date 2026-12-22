// Sign in with Google, the browser's side. The backend does the real work (routes/auth/google_auth.py).
//
//   1. startGoogleSignIn()  → GET /api/auth/google/start
//                             The answer sets an HttpOnly cookie (state, nonce, PKCE verifier) and gives
//                             us Google's sign-in link. We remember which door was used, then leave for Google.
//   2. Google sends the browser back to /login/google?code=...&state=...
//   3. components/GoogleCallback.tsx → POST /api/auth/google/callback { code, state }
//                             The browser adds the cookie by itself. The answer is Snip's JWT, as after the emailed code.

import { api } from "./api";

type GoogleStart = { authorization_url: string; redirect_uri: string; expires_in_minutes: number };

export type Door = "member" | "admin";

// sessionStorage survives the trip to Google and back in the same tab.
const DOOR_KEY = "snip-google-door";

export async function startGoogleSignIn(door: Door) {
  const { authorization_url } = await api<GoogleStart>("/auth/google/start");
  sessionStorage.setItem(DOOR_KEY, door);
  window.location.assign(authorization_url); // a full page visit to accounts.google.com
}

/** Which door started the Google sign-in (the next start overwrites it). */
export function googleDoor(): Door {
  return sessionStorage.getItem(DOOR_KEY) === "admin" ? "admin" : "member";
}
