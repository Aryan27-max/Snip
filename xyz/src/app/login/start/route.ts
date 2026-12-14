// "Login with Snip" → here. Makes the PKCE verifier, state and nonce, keeps them in a signed
// cookie, and sends the browser to Snip's authorize page (handshake 1 starts).

import { NextResponse, type NextRequest } from "next/server";
import { NotConfigured, settings } from "@/lib/config";
import { sign } from "@/lib/signed-cookie";
import { authorizeUrl, newLogin, SnipError, WrongIssuer } from "@/lib/snip";
import { cookieOptions, LOGIN_COOKIE, LOGIN_SECONDS } from "@/lib/session";

export async function GET(request: NextRequest) {
  try {
    const s = settings();
    const login = newLogin();
    const response = NextResponse.redirect(await authorizeUrl(s, login));
    response.cookies.set(LOGIN_COOKIE, sign(login, LOGIN_SECONDS, s.sessionSecret), cookieOptions("/login", LOGIN_SECONDS));
    return response;
  } catch (error) {
    console.error("[xyz] couldn't start Login with Snip:", (error as Error).message);
    // Most specific first: WrongIssuer is a kind of SnipError, so it must be checked before it.
    const code =
      error instanceof NotConfigured ? "setup"
      : error instanceof WrongIssuer ? "issuer"
      : error instanceof SnipError ? "unreachable"
      : "failed";
    return NextResponse.redirect(new URL(`/?error=${code}`, request.url));
  }
}
