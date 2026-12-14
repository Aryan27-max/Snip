// XYZ's check of Snip's ID token (src/lib/snip.ts), attacked from every side.
// Run:  npm test      (Node's own test runner; no extra packages)
//
// No real Snip needed: we make our own RSA key pair, pretend to be Snip by answering fetch() with a
// discovery document and a JWKS holding the public half, and sign test tokens with the private half.

import { generateKeyPairSync, createHmac, sign, type KeyObject } from "node:crypto";
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { discovery, verifyIdToken, WrongIssuer } from "../src/lib/snip.ts";
import type { Settings } from "../src/lib/config.ts";

const ISSUER = "http://snip.test/api";
const CLIENT_ID = "snip_aaaaaaaaaaaaaaaaaaaaaaaa";
const NONCE = "nonce-from-the-cookie";
const settings: Settings = {
  issuer: ISSUER,
  clientId: CLIENT_ID,
  clientSecret: "unused",
  baseUrl: "http://localhost:3002",
  redirectUri: "http://localhost:3002/login/snip",
  sessionSecret: "unused",
  secureCookies: false,
};

const newKey = (kid: string) => ({ kid, ...generateKeyPairSync("rsa", { modulusLength: 2048 }) });
const snipKey = newKey("key-1");
const strangerKey = newKey("key-1"); // same kid as Snip's, different key
let published = [snipKey]; // what Snip's JWKS currently lists

// Pretend to be Snip: discovery and JWKS.
globalThis.fetch = (async (url: string | URL) => {
  const path = new URL(url).pathname;
  const body =
    path === "/api/.well-known/openid-configuration"
      ? { issuer: ISSUER, authorization_endpoint: "http://snip.test/oauth/authorize", token_endpoint: `${ISSUER}/oauth/token`, jwks_uri: `${ISSUER}/.well-known/jwks.json` }
      : { keys: published.map((k) => ({ ...k.publicKey.export({ format: "jwk" }), kid: k.kid, alg: "RS256", use: "sig" })) };
  return new Response(JSON.stringify(body), { status: 200 });
}) as typeof fetch;

const b64 = (value: object) => Buffer.from(JSON.stringify(value)).toString("base64url");
const now = () => Math.floor(Date.now() / 1000);
const goodClaims = () => ({ iss: ISSUER, sub: "1", aud: CLIENT_ID, iat: now(), exp: now() + 600, nonce: NONCE, role: "admin", email: "riya@sniptest.in", name: "Riya Kapoor" });

function token(claims: object, key: { kid: string; privateKey: KeyObject } = snipKey, header: object = { alg: "RS256", kid: key.kid }) {
  const unsigned = `${b64(header)}.${b64(claims)}`;
  return `${unsigned}.${sign("sha256", Buffer.from(unsigned), key.privateKey).toString("base64url")}`;
}

async function refused(idToken: string, why: RegExp) {
  await assert.rejects(verifyIdToken(settings, idToken, NONCE), why);
}

beforeEach(() => {
  published = [snipKey];
});

// First on purpose: discovery is cached once it succeeds, and this one must not succeed.
test("a SNIP_ISSUER that isn't what Snip calls itself is a setup error, not 'Snip is down'", async () => {
  await assert.rejects(discovery({ ...settings, issuer: "http://localhost:3000/api" }), WrongIssuer);
});

test("a good token gives who signed in", async () => {
  const user = await verifyIdToken(settings, token(goodClaims()), NONCE);
  assert.deepEqual(user, { sub: "1", role: "admin", name: "Riya Kapoor", email: "riya@sniptest.in" });
});

test("aud may be a list, as long as it includes XYZ", async () => {
  await verifyIdToken(settings, token({ ...goodClaims(), aud: ["someone-else", CLIENT_ID] }), NONCE);
});

test("a token made for another app is refused (aud)", () => refused(token({ ...goodClaims(), aud: "snip_bbbbbbbbbbbbbbbbbbbbbbbb" }), /aud/));
test("a token from another issuer is refused (iss)", () => refused(token({ ...goodClaims(), iss: "https://evil.example/api" }), /iss/));
test("a replayed token with someone else's nonce is refused", () => refused(token({ ...goodClaims(), nonce: "old-nonce" }), /nonce/));
test("a token with no nonce is refused", () => refused(token({ ...goodClaims(), nonce: undefined }), /nonce/));
test("an expired token is refused", () => refused(token({ ...goodClaims(), exp: now() - 120 }), /expired/));
test("a token from the future is refused", () => refused(token({ ...goodClaims(), iat: now() + 600 }), /future/));
test("a role other than admin or viewer is refused", () => refused(token({ ...goodClaims(), role: "owner" }), /role/));

test("a token signed by someone else's key (same kid) is refused", () => refused(token(goodClaims(), strangerKey), /signature/));

test("an edited payload breaks the signature", async () => {
  const [header, , signature] = token(goodClaims()).split(".");
  await refused(`${header}.${b64({ ...goodClaims(), sub: "2" })}.${signature}`, /signature/);
});

test('alg "none" is refused', () => refused(`${b64({ alg: "none", kid: "key-1" })}.${b64(goodClaims())}.`, /none/));

test("HS256 signed with the public key is refused (the classic alg confusion)", async () => {
  const header = { alg: "HS256", kid: "key-1" };
  const publicPem = snipKey.publicKey.export({ format: "pem", type: "spki" });
  const unsigned = `${b64(header)}.${b64(goodClaims())}`;
  await refused(`${unsigned}.${createHmac("sha256", publicPem).update(unsigned).digest("base64url")}`, /HS256/);
});

test("a key Snip doesn't publish is refused", () => refused(token(goodClaims(), newKey("key-unknown")), /doesn't publish/));

test("after Snip rotates its key, the new key is fetched and works", async () => {
  await verifyIdToken(settings, token(goodClaims()), NONCE); // keys cached
  const rotated = newKey("key-2");
  published = [rotated, snipKey];
  await verifyIdToken(settings, token(goodClaims(), rotated), NONCE);
});

test("something that isn't a JWT is refused", () => refused("abc.def", /isn't a JWT/));
