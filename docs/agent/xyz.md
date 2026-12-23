# XYZ, the example app

_Checked against commit `121692a` on 2026-12-24._

XYZ (`xyz/`) is a small outside app that signs people in with **Login with Snip**, the way a customer's own app
would. It proves the provider works end to end, and it shows the checks every app must make on Snip's ID tokens.
It's Next.js 16 with server routes only for the sign-in, and no JWT library: it checks tokens with `node:crypto`,
so every step is visible.

```bash
cd xyz && npm run dev     # http://localhost:3002
cd xyz && npm test        # its unit tests (node --test)
```

## Setting it up

1. In Snip, open **Snip Cloud → New project** (admins and coordinators), with the redirect address
   `http://localhost:3002/login/snip`, and add the people who may sign in, each tagged `admin` or `viewer`.
2. Copy `xyz/.env.example` to `xyz/.env.local` (git-ignored) and fill in:

| Setting | What |
|---|---|
| `SNIP_ISSUER` | Snip's issuer, exactly as its discovery document says: Snip's `OAUTH_ISSUER`, by default `APP_BASE_URL` + `/api` (`http://localhost:3000/api`) |
| `SNIP_CLIENT_ID`, `SNIP_CLIENT_SECRET` | the project's client ID and secret. The secret is shown once, when the project is made |
| `XYZ_BASE_URL` | where XYZ runs (default `http://localhost:3002`). The redirect address is this + `/login/snip` |
| `XYZ_SESSION_SECRET` | any long random string: it signs XYZ's cookies |

Until the four required ones are set, "Login with Snip" comes straight back with a setup error (`settings()` in
`src/lib/config.ts` checks them).

## The sign-in, step by step

| Step | Where | What happens |
|---|---|---|
| 1 | `/` | one button, "Login with Snip": a plain link to `/login/start` (the sign-in is a series of full-page trips) |
| 2 | `/login/start` | makes a `state` (16 random bytes), a `nonce` (16) and a PKCE verifier (32 bytes, 43 characters); keeps them in the signed `xyz_login` cookie; sends the browser to Snip's `authorization_endpoint` with `response_type=code`, the client ID, the redirect address, `scope=openid email profile`, the state, the nonce and `code_challenge` = base64url(SHA-256(verifier)) with `S256` |
| 3 | Snip | the person signs in (or is already) and presses "Allow" ([`security.md`](security.md)) |
| 4 | `/login/snip?code=…&state=…` | the state must match the cookie's (the trip started in this browser); the code is swapped **server to server** at Snip's `token_endpoint` with the client secret and the verifier; the ID token is checked (below); XYZ starts its own session, `xyz_session`, and shows `/welcome` |
| 5 | `/welcome`, `/logout` | shows who you are. "Sign out" is a POST to `/logout`, which refuses another site's form (a different `Origin`) and ends XYZ's session only. Snip's session stays, so the next sign-in is one click |

`?error=access_denied` comes back when the person presses "Deny". The client secret never reaches the browser.

## How it checks Snip's ID token

`verifyIdToken()` in `src/lib/snip.ts`, in this order:

1. It's a JWT: three base64url parts.
2. `alg` is `RS256`. `none` is refused, and so is HS256 signed with the public key (the classic "alg confusion").
3. The `kid` names one of Snip's public keys from `jwks_uri`. Keys are kept an hour; an unknown `kid` makes XYZ fetch
   them again once, which is how a rotated key starts working.
4. The RS256 signature checks out with that key.
5. `iss` equals the issuer in Snip's discovery document.
6. `aud` is XYZ's client ID (or a list that includes it).
7. `exp` hasn't passed and `iat` isn't in the future, with 60 seconds of leeway for clock differences.
8. `nonce` equals the one XYZ put in the link (compared in constant time), so an old token can't be replayed.
9. `sub` is there, and `role` is `admin` or `viewer`.

Discovery (`{SNIP_ISSUER}/.well-known/openid-configuration`) is also kept an hour. If the issuer it names isn't
`SNIP_ISSUER` exactly, XYZ says it's a setup mistake (`WrongIssuer`), not that Snip is down. Calls to Snip give up
after 5 seconds.

## XYZ's cookies

| Cookie | Holds | Life | Path |
|---|---|---|---|
| `xyz_login` | state, nonce and PKCE verifier while the person is at Snip | 10 minutes | `/login` |
| `xyz_session` | who signed in: `sub`, `name`, `email`, `role` | 8 hours | `/` |

Both are HttpOnly, SameSite=Lax, and Secure when `XYZ_BASE_URL` is https. They're **signed, not encrypted**
(`src/lib/signed-cookie.ts`: base64url(JSON) plus an HMAC-SHA256 with `XYZ_SESSION_SECRET`), so nobody can edit
them, but the browser can read them. Nothing secret goes in except the verifier, which only matters to that
browser.

## Tests

`npm test` runs `xyz/tests/` with Node's own test runner:

- `id-token.test.ts` (17 tests): a good token, and each way a bad one is refused: wrong `aud` or `iss`, another
  nonce or none, expired, from the future, an unknown role, another key with the same `kid`, an edited payload,
  `alg: none`, HS256 with the public key, a key Snip doesn't publish, a rotated key, something that isn't a JWT,
  and a wrong `SNIP_ISSUER`.
- `signed-cookie.test.ts` (5 tests): a cookie reads back, an edited one (making yourself admin) is refused, and
  so are one with another secret, an expired one and a broken one.

The provider's side is tested in the backend: `tests/auth/test_authorize.py`, `test_token.py` and
`test_discovery.py` ([`testing.md`](testing.md)).

## Changing it

XYZ is an example: keep it small and readable, with every check written out. If Snip's ID token changes (a new
claim, a new rule), update `verifyIdToken()`, its tests and [`security.md`](security.md) together.
