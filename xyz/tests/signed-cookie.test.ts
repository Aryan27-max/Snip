// XYZ's signed cookies (src/lib/signed-cookie.ts): xyz_login holds the state, nonce and PKCE verifier;
// xyz_session holds who you are. Nobody may edit them, and they must expire.

import assert from "node:assert/strict";
import { test } from "node:test";
import { sign, verify } from "../src/lib/signed-cookie.ts";

const SECRET = "test-secret-for-xyz-cookies-0123456789";

test("a cookie reads back what was signed", () => {
  const cookie = sign({ state: "s", nonce: "n", verifier: "v" }, 600, SECRET);
  assert.deepEqual(verify<{ state: string }>(cookie, SECRET)?.state, "s");
});

test("an edited value is refused (e.g. making yourself admin)", () => {
  const [, signature] = sign({ sub: "3", role: "viewer" }, 600, SECRET).split(".");
  const edited = Buffer.from(JSON.stringify({ sub: "3", role: "admin", exp: 9999999999 })).toString("base64url");
  assert.equal(verify(`${edited}.${signature}`, SECRET), null);
});

test("a cookie signed with another secret is refused", () => {
  assert.equal(verify(sign({ sub: "1" }, 600, "another-secret"), SECRET), null);
});

test("an expired cookie is refused", () => {
  assert.equal(verify(sign({ sub: "1" }, -1, SECRET), SECRET), null);
});

test("missing or broken cookies are refused", () => {
  for (const cookie of [undefined, "", "no-dot", ".", "abc.def", "!!!.???"]) assert.equal(verify(cookie, SECRET), null);
});
