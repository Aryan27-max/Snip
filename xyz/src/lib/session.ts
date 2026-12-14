// XYZ's own cookies:
//   xyz_login    10 minutes, only on /login: the state, nonce and PKCE verifier while you're away at Snip
//   xyz_session  8 hours: who you are in XYZ, once Snip's ID token checked out
// Both HttpOnly (page scripts can't read them), SameSite=Lax, signed with XYZ_SESSION_SECRET.

import { cookies } from "next/headers";
import { settings } from "./config";
import type { SnipUser } from "./snip";
import { verify } from "./signed-cookie";

export const LOGIN_COOKIE = "xyz_login";
export const SESSION_COOKIE = "xyz_session";
export const LOGIN_SECONDS = 10 * 60;
export const SESSION_SECONDS = 8 * 60 * 60;

export function cookieOptions(path: string, maxAge: number) {
  return { httpOnly: true, sameSite: "lax" as const, secure: settings().secureCookies, path, maxAge };
}

/** The signed-in XYZ user, or null. For server pages. */
export async function currentUser(): Promise<SnipUser | null> {
  try {
    const store = await cookies();
    return verify<SnipUser>(store.get(SESSION_COOKIE)?.value, settings().sessionSecret);
  } catch {
    return null; // not configured yet
  }
}
