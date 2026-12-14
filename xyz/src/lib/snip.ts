// Login with Snip, from the app's side. The same steps Snip itself uses for "Continue with Google":
//
//   newLogin()       make a PKCE verifier (+ its challenge), a state and a nonce
//   authorizeUrl()   the link to Snip's authorize page                       → handshake 1, in the browser
//   swapCode()       server to server: code + client secret + verifier → ID token   → handshake 2
//   verifyIdToken()  check Snip's RS256 signature with its public keys, then iss, aud, exp, nonce
//
// Everything here runs on XYZ's server. The client secret never reaches the browser.

import { createHash, createPublicKey, randomBytes, timingSafeEqual, verify as verifySignature, type JsonWebKey } from "node:crypto";
import type { Settings } from "./config";

export class SnipError extends Error {}

/** Snip answered, but calls itself by another issuer than SNIP_ISSUER: a setup mistake, not Snip being down. */
export class WrongIssuer extends SnipError {
  constructor(expected: string, actual: string) {
    super(`SNIP_ISSUER is "${expected}", but Snip calls itself "${actual}". Put that in xyz/.env.local.`);
  }
}

type Discovery = { issuer: string; authorization_endpoint: string; token_endpoint: string; jwks_uri: string };
type Jwk = JsonWebKey & { kid?: string };

export type SnipUser = { sub: string; name?: string; email?: string; role: "admin" | "viewer" };
export type Login = { state: string; nonce: string; verifier: string };

const HOUR = 60 * 60 * 1000;
let discoveryCache: { value: Discovery; until: number } | null = null;
let keysCache: { value: Jwk[]; until: number } | null = null;

async function getJson<T>(url: string, init?: RequestInit): Promise<{ status: number; body: T }> {
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers: { ...init?.headers, "ngrok-skip-browser-warning": "true" }, // in case Snip runs behind ngrok
      signal: AbortSignal.timeout(5000),
      cache: "no-store",
    });
  } catch {
    throw new SnipError(`Can't reach Snip at ${new URL(url).origin}. Is it running?`);
  }
  try {
    return { status: response.status, body: (await response.json()) as T };
  } catch {
    throw new SnipError(`Snip answered ${url} with something that isn't JSON.`);
  }
}

/** Snip's discovery document: where its pages and keys are. Kept for an hour. */
export async function discovery(s: Settings): Promise<Discovery> {
  if (discoveryCache && discoveryCache.until > Date.now()) return discoveryCache.value;
  const { status, body } = await getJson<Discovery>(`${s.issuer}/.well-known/openid-configuration`);
  if (status !== 200 || !body.authorization_endpoint || !body.token_endpoint || !body.jwks_uri) {
    throw new SnipError("Snip's discovery document is missing or incomplete.");
  }
  // OpenID Connect rule: the document must name the same issuer we asked. Otherwise SNIP_ISSUER is wrong.
  if (body.issuer !== s.issuer) throw new WrongIssuer(s.issuer, body.issuer);
  discoveryCache = { value: body, until: Date.now() + HOUR };
  return body;
}

/** Snip's public keys. Kept for an hour; fetched again once if a token names a key we don't have (rotation). */
async function publicKeys(s: Settings, refresh = false): Promise<Jwk[]> {
  if (!refresh && keysCache && keysCache.until > Date.now()) return keysCache.value;
  const { status, body } = await getJson<{ keys: Jwk[] }>((await discovery(s)).jwks_uri);
  if (status !== 200 || !Array.isArray(body.keys)) throw new SnipError("Couldn't read Snip's public keys.");
  keysCache = { value: body.keys, until: Date.now() + HOUR };
  return body.keys;
}

const random = (bytes: number) => randomBytes(bytes).toString("base64url");

export function newLogin(): Login {
  return { state: random(16), nonce: random(16), verifier: random(32) }; // 32 bytes → a 43-character verifier
}

export async function authorizeUrl(s: Settings, login: Login): Promise<string> {
  const url = new URL((await discovery(s)).authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: s.clientId,
    redirect_uri: s.redirectUri,
    scope: "openid email profile",
    state: login.state,
    nonce: login.nonce,
    code_challenge: createHash("sha256").update(login.verifier).digest("base64url"), // only the hash goes in the link
    code_challenge_method: "S256",
  }).toString();
  return url.toString();
}

/** Handshake 2: the one-time code → Snip's ID token. Server to server, with the client secret and the verifier. */
export async function swapCode(s: Settings, code: string, verifier: string): Promise<string> {
  const { status, body } = await getJson<{ id_token?: string; error?: string; error_description?: string }>(
    (await discovery(s)).token_endpoint,
    {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "authorization_code",
        code,
        redirect_uri: s.redirectUri,
        client_id: s.clientId,
        client_secret: s.clientSecret,
        code_verifier: verifier,
      }),
    },
  );
  if (status !== 200 || !body.id_token) throw new SnipError(`Snip refused the code: ${body.error ?? status} (${body.error_description ?? "no details"}).`);
  return body.id_token;
}

function part<T>(text: string): T {
  return JSON.parse(Buffer.from(text, "base64url").toString()) as T;
}

/** Checks the ID token and returns who signed in. Throws SnipError on any problem. */
export async function verifyIdToken(s: Settings, idToken: string, nonce: string): Promise<SnipUser> {
  const pieces = idToken.split(".");
  if (pieces.length !== 3) throw new SnipError("The ID token isn't a JWT.");
  const [headerText, payloadText, signatureText] = pieces;
  const header = part<{ alg?: string; kid?: string }>(headerText);

  // 1. The signature: RS256 only (never "none" or HS256), with the Snip key the token names.
  if (header.alg !== "RS256") throw new SnipError(`The ID token uses ${header.alg}, not RS256.`);
  let jwk = (await publicKeys(s)).find((key) => key.kid === header.kid);
  if (!jwk) jwk = (await publicKeys(s, true)).find((key) => key.kid === header.kid); // Snip may have a new key
  if (!jwk) throw new SnipError("The ID token was signed with a key Snip doesn't publish.");
  const valid = verifySignature(
    "sha256",
    Buffer.from(`${headerText}.${payloadText}`),
    createPublicKey({ key: jwk, format: "jwk" }),
    Buffer.from(signatureText, "base64url"),
  );
  if (!valid) throw new SnipError("The ID token's signature is wrong.");

  // 2. The claims.
  const claims = part<Record<string, unknown>>(payloadText);
  const now = Math.floor(Date.now() / 1000);
  const leeway = 60; // seconds of clock difference we forgive
  if (claims.iss !== (await discovery(s)).issuer) throw new SnipError("The ID token wasn't issued by Snip (iss).");
  const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (!aud.includes(s.clientId)) throw new SnipError("The ID token is meant for another app (aud).");
  if (typeof claims.exp !== "number" || claims.exp < now - leeway) throw new SnipError("The ID token has expired (exp).");
  if (typeof claims.iat === "number" && claims.iat > now + leeway) throw new SnipError("The ID token is from the future (iat).");
  const tokenNonce = Buffer.from(String(claims.nonce ?? ""));
  const ourNonce = Buffer.from(nonce);
  if (tokenNonce.length !== ourNonce.length || !timingSafeEqual(tokenNonce, ourNonce)) {
    throw new SnipError("The ID token's nonce isn't the one we sent (a replayed token?).");
  }
  if (typeof claims.sub !== "string" || (claims.role !== "admin" && claims.role !== "viewer")) {
    throw new SnipError("The ID token is missing sub or role.");
  }
  return {
    sub: claims.sub,
    role: claims.role,
    name: typeof claims.name === "string" ? claims.name : undefined,
    email: typeof claims.email === "string" ? claims.email : undefined,
  };
}
