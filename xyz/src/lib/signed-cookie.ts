// Small signed cookies, so nobody can edit them:   base64url(JSON) . base64url(HMAC-SHA256)
// Signed, not encrypted: the browser can read the JSON, so nothing secret goes in except values
// that only matter to this same browser (like the PKCE verifier during sign-in).

import { createHmac, timingSafeEqual } from "node:crypto";

function mac(data: string, secret: string): Buffer {
  return createHmac("sha256", secret).update(data).digest();
}

/** value + an expiry time → the cookie's text. */
export function sign(value: object, maxAgeSeconds: number, secret: string): string {
  const data = Buffer.from(JSON.stringify({ ...value, exp: Math.floor(Date.now() / 1000) + maxAgeSeconds })).toString("base64url");
  return `${data}.${mac(data, secret).toString("base64url")}`;
}

/** The value, or null if the cookie is missing, edited, signed with another secret, or expired. */
export function verify<T>(cookie: string | undefined, secret: string): T | null {
  if (!cookie) return null;
  const [data, signature] = cookie.split(".");
  if (!data || !signature) return null;
  const expected = mac(data, secret);
  const given = Buffer.from(signature, "base64url");
  if (given.length !== expected.length || !timingSafeEqual(given, expected)) return null; // same time whatever differs
  try {
    const value = JSON.parse(Buffer.from(data, "base64url").toString()) as T & { exp: number };
    return value.exp > Date.now() / 1000 ? value : null;
  } catch {
    return null;
  }
}
