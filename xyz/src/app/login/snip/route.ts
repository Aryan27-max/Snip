// Snip sends the browser back here: /login/snip?code=…&state=…   (or ?error=access_denied&state=…)
// This exact address must be listed on the project in Snip Cloud.
//   1. the state must match our cookie        (this return trip belongs to a sign-in started in THIS browser)
//   2. swap the code, server to server         (handshake 2: client secret + PKCE verifier)
//   3. check the ID token                      (signature, iss, aud, exp, nonce)
//   4. start XYZ's own session and say welcome

import { timingSafeEqual } from "node:crypto";
import { NextResponse, type NextRequest } from "next/server";
import { settings } from "@/lib/config";
import { sign, verify } from "@/lib/signed-cookie";
import { swapCode, verifyIdToken, type Login } from "@/lib/snip";
import { cookieOptions, LOGIN_COOKIE, SESSION_COOKIE, SESSION_SECONDS } from "@/lib/session";

function sameText(a: string, b: string) {
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && timingSafeEqual(x, y);
}

export async function GET(request: NextRequest) {
  const params = request.nextUrl.searchParams;
  const home = (error: string) => {
    const response = NextResponse.redirect(new URL(`/?error=${error}`, request.url));
    response.cookies.delete({ name: LOGIN_COOKIE, path: "/login" }); // one sign-in, one cookie
    return response;
  };

  try {
    const s = settings();
    const login = verify<Login>(request.cookies.get(LOGIN_COOKIE)?.value, s.sessionSecret);
    if (!login) return home("expired"); // no sign-in started here, or it took over 10 minutes
    if (!sameText(params.get("state") ?? "", login.state)) return home("state"); // someone else's sign-in
    if (params.get("error")) return home(params.get("error") === "access_denied" ? "denied" : "failed");
    const code = params.get("code");
    if (!code) return home("failed");

    const idToken = await swapCode(s, code, login.verifier);
    const user = await verifyIdToken(s, idToken, login.nonce);

    const response = NextResponse.redirect(new URL("/welcome", request.url));
    response.cookies.delete({ name: LOGIN_COOKIE, path: "/login" });
    response.cookies.set(SESSION_COOKIE, sign(user, SESSION_SECONDS, s.sessionSecret), cookieOptions("/", SESSION_SECONDS));
    console.log(`[xyz] ${user.email ?? user.sub} signed in with Snip as ${user.role}`);
    return response;
  } catch (error) {
    console.error("[xyz] Login with Snip failed:", (error as Error).message);
    return home("failed");
  }
}
