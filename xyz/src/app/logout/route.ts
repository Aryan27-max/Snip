// "Sign out" (a form POST from /welcome). Ends XYZ's session only; the Snip session stays,
// so the next "Login with Snip" is one click.

import { NextResponse, type NextRequest } from "next/server";
import { SESSION_COOKIE } from "@/lib/session";

export async function POST(request: NextRequest) {
  // Only our own page may sign you out (another site's form would come with a different Origin).
  const origin = request.headers.get("origin");
  if (origin && origin !== request.nextUrl.origin) return new NextResponse("Forbidden", { status: 403 });
  const response = NextResponse.redirect(new URL("/", request.url), 303); // 303: follow with a GET
  response.cookies.delete({ name: SESSION_COOKIE, path: "/" });
  return response;
}
