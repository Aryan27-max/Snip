# Security

_Checked against commit `121692a` on 2026-12-24._

How Snip keeps accounts, sessions and company data safe. Every rule here is deliberate, and most have a test.
Never weaken one to make something easier: change the design and this page together, on the owner's say-so
(see [`guardrails/`](guardrails/README.md)).

## At a glance

| What | How it's kept safe | Code |
|---|---|---|
| Passwords | 12 to 128 characters, no common or personal ones; stored as bcrypt of SHA-256 | `services/auth/passwords.py`, `middleware/auth.py` |
| Sign-in codes | 6 digits, 10 minutes, 5 wrong tries, work once; stored as an HMAC | `services/auth/otp.py` |
| Invite and reset links | 32 random bytes; only a SHA-256 is stored; work once | `services/auth/magic_link.py` |
| Sessions | a random secret in an HttpOnly cookie; only its SHA-256 is stored; 12 hours at most, 30 minutes idle | `services/auth/sessions.py` |
| Changes from other sites | SameSite=Lax cookies, plus the `X-CSRF-Token` header on every change | `services/auth/sessions.py`, `middleware/auth.py` |
| One company's data | row-level security in Postgres: the app can't see another company's rows | `database/tenant.py`, [`database.md`](database.md) |
| Who may do what | roles and actions, checked on every route | `middleware/permissions.py`, [`api.md`](api.md) |
| Login with Snip | exact redirect addresses, PKCE, one-time codes, hashed client secrets, RS256 ID tokens | `services/auth/oauth_*.py`, `services/auth/signing_keys.py` |
| Sign in with Google | state, nonce and PKCE in a signed cookie; every ID token check from the spec | `services/auth/google_*.py` |
| Codes and links in queued emails | encrypted while they wait in RabbitMQ and in `email_log` | `services/notify/mailer.py` |
| Visitors' IPs | only an HMAC of the IP is saved with a click | `services/links/clicks.py` |
| Abuse | rate limits per email, IP, person and short code | `services/rate_limit.py`, [`redis.md`](redis.md) |
| Secrets | in `.env`, `keys/` and `xyz/.env.local`, all git-ignored; never printed or logged | [`config.md`](config.md) |

## Signing in

| Who | Ways to sign in |
|---|---|
| Members, coordinators, viewers | password; or an emailed code alone; or Google |
| Admins | password **and then** an emailed code; or Google **and then** an emailed code. Never a code alone |

- **People only join by invite.** A company starts with its first admin, who confirms the sign-up with a code. Its
  email domain must not be a free provider's (`services/org/public_domains.py`: gmail.com and the like), and
  everyone invited must have an email in that domain (`WRONG_DOMAIN`). Google never creates an account.
- **Answers give nothing away.** A wrong email, a wrong password and an account that isn't active all get the same 401
  `INVALID_CREDENTIALS`, and a check against a decoy bcrypt hash makes them take the same time. Asking for a code, or
  for a password reset, gets the same answer whether or not the account exists. A wrong, expired or used code, or one
  for an account that doesn't exist, gets the same 400 `CODE_INVALID`. Answers show emails masked (`r***@example.com`,
  `mask_email`).
- **Rate limits.** The sign-in routes are limited per email and per IP, and refuse when Redis can't count (they
  "fail closed"). Signed-in requests are limited per person, 120 a minute. The rules are in [`redis.md`](redis.md).
- **Disabling a person** ends all their sessions at once, and every request checks that the person is still active.

## Passwords

- **Rules** (NIST SP 800-63B): 12 to 128 characters, any characters (passphrases work); not a common or breached
  password, even with digits or symbols around it; not one character repeated or a run like `123456789012`; not
  containing the person's email name, own name or company name. With `PWNED_PASSWORDS_CHECK=true`, also not in
  Have I Been Pwned's list: only the first 5 characters of the SHA-1 leave the server.
- **Storage:** SHA-256 first (bcrypt only reads 72 bytes), then bcrypt with `BCRYPT_ROUNDS` (12), in a thread so
  the server doesn't stall. bcrypt keeps its own salt inside the hash.
- **Never logged or stored as typed**, and never in an error message.
- **Changing one:** there is no "change my password" while signed in. A password changes by a reset: an emailed
  code (`/auth/forgot-password`) or an admin's 30-minute link (`/auth/reset-password`). Either way every session of
  that person ends, half-finished codes die, and a "password changed" email goes out.

## Sign-in codes

- 6 digits, for one purpose only: `signup`, `signin`, `second_step` (admin after password), `google_step` (admin
  after Google) or `reset`. A code made for one doesn't work for another.
- Lives `OTP_MINUTES` (10), works once, and allows `OTP_MAX_ATTEMPTS` (5) wrong tries; then 429 `CODE_LOCKED`. A
  new code can be asked for after `OTP_RESEND_SECONDS` (60).
- Stored as HMAC-SHA256 keyed with `JWT_SECRET`, never as digits. With minutes to live and 5 tries, a code can't be
  guessed, and a copy of the database alone isn't enough to work one out.

## Invite and reset links

- The token is 32 random bytes (43 URL-safe characters). Only its SHA-256 is stored, so a copy of the database
  can't be turned into working links. Plain SHA-256 is enough for a long random token; bcrypt is for passwords.
- One row per person per purpose: a new link replaces the old one. A link is valid, then used (it works once),
  revoked (the admin pressed Revoke) or expired. Invites last 24, 48 or 168 hours (the admin picks); reset links
  `RESET_LINK_MINUTES` (30).
- Rows stay after a link stops working, so the page it opens can say which of those happened.
- The web app checks a link with `GET /auth/link?purpose=…&token=…` before showing its form. The token is in the
  address, so uvicorn's access log keeps it: treat that log as secret
  ([`guardrails/security.md`](guardrails/security.md), S1; [`known-limits.md`](known-limits.md)).

## Sessions and cookies

| Cookie | Holds | Readable by the page | Life |
|---|---|---|---|
| `snip_session` | the session's random secret (32 bytes) | no (HttpOnly) | the session |
| `snip_csrf` | HMAC(`JWT_SECRET`, secret): the CSRF value | yes, so the page can copy it into the header | the session |
| `snip_google_login` | a JWT signed with `JWT_SECRET`: state, nonce, PKCE verifier | no | `GOOGLE_LOGIN_MINUTES` (10) |

- Session cookies are `SameSite=Lax`, `Path=/`, and `Secure` when `APP_BASE_URL` is https.
- The `sessions` table keeps only SHA-256(secret), who it belongs to, how they signed in and when it ends. Each
  request hashes the cookie and looks it up, so signing out (deleting the row) works at once, everywhere.
- A session ends `SESSION_HOURS` (12) after sign-in, however busy, or after `SESSION_IDLE_MINUTES` (30) without a
  request. Also: sign out (this browser), sign out everywhere, a password reset (every browser), or the person being
  disabled. An ended row is deleted when it's next seen; the clean-up job removes the rest.
- `last_seen_at` is written at most once a minute, not on every request.
- **CSRF:** every POST, PUT, PATCH and DELETE must send `X-CSRF-Token` equal to the `snip_csrf` value, compared in
  constant time; otherwise 403 `CSRF_FAILED`. Another site can't read our cookies, so it can't make the header. The
  value is derived from the session's secret, so it only works with its own session.
- The same session signs a person in to Snip and to the Login with Snip authorize page.

## Who can see what

- **Row-level security.** The app connects as `snip_app`, which can't bypass it. Each transaction tells Postgres who
  is asking: `snip.company_id`, `snip.user_id` and `snip.role` (a role, or `system` for work done for nobody in
  particular, still inside one company). With nothing set, every policy is false and a query sees no rows. Before
  sign-in, `snip_find(kind, secret)` (SECURITY DEFINER) finds the company and person from something only the right
  person holds (an email, a session cookie, a link token, a Google id, …), and returns two numbers, never rows. The
  settings are transaction-local, so a pooled connection never carries them on. All of it: [`database.md`](database.md).
- **Roles and actions.** Each route needs an action, and each action lists the roles that may do it
  ([`api.md`](api.md), "Who may call what"). Inside a workspace, the person's workspace role decides who may change
  a link.
- **System health** shows every company's traffic, so only admins of the company whose domain is
  `OPS_COMPANY_DOMAIN` see it. Not set: nobody.
- **The audit log is append-only:** the app may add and read rows, never change or delete them.

## Login with Snip (Snip as a sign-in provider)

An app (like XYZ) signs its users in with their Snip accounts, using OpenID Connect's authorization code flow.

1. **The authorize link.** Snip checks `client_id`, then that `redirect_uri` is one of the project's addresses,
   character for character. Until both pass, Snip shows its own error page and never redirects, so nobody can use
   Snip to send people or codes to their own site. Then: `response_type=code` only, `openid` in the scope,
   a `state`, a `nonce`, and a PKCE `code_challenge` with method `S256` only (never `plain`).
2. **Sign-in and consent.** The person signs in with their normal Snip session, must be on the project's allowlist,
   and approves the app once ("Allow" is remembered). "Allow" is a POST with the CSRF header, so another site can't
   approve an app for them.
3. **The code.** A one-time code goes to the listed address with the app's `state`. It lasts
   `OAUTH_CODE_SECONDS` (60).
4. **The token endpoint** (`POST /oauth/token`, server to server): the client secret's SHA-256 must match; the code
   must exist and belong to the app (it's deleted as soon as it's found, so it works once even if a later check
   fails); the same `redirect_uri`; the PKCE verifier must match the challenge; and the person must still be active
   and on the allowlist.
5. **The ID token:** RS256, signed with Snip's private key. It holds `iss` (`OAUTH_ISSUER`), `sub` (the person's id),
   `aud` (the app's `client_id`), `iat`, `exp` (`OAUTH_ID_TOKEN_MINUTES`, 10), the app's `nonce`, `role` (Snip's own
   claim: the person's tag on this app, `admin` or `viewer`), and, by scope, `email` (with `email_verified`) and `name`.
   Apps check it with the public key from `/.well-known/jwks.json`.

- **Client secrets** are 43 random characters, shown once when made; only their SHA-256 is stored.
- **The signing key** is a 2048-bit RSA key in `keys/snip_signing_key.pem` (git-ignored, readable only by its
  owner), made on first use. Its `kid` is the RFC 7638 thumbprint. To rotate it, delete the file: a new one is made,
  and every token signed with the old key stops verifying.
- **No framing:** the web app's `/oauth/*` pages send `X-Frame-Options: DENY` and `frame-ancestors 'none'`, so a
  hidden frame can't trick someone into pressing "Allow".

## Sign in with Google (Snip as a client)

1. `/auth/google/start` makes a `state`, a `nonce` and a PKCE verifier, and keeps them in the signed
   `snip_google_login` cookie.
2. Google sends the browser back to the web app's `/login/google`, which posts the code and state to
   `/auth/google/callback`. The state must match the cookie's.
3. Snip swaps the code at Google, then checks the ID token: the signature (Google's public keys), `aud` (our client
   id), `exp`/`iat` (60 seconds of leeway), `iss` (Google), the `nonce` (the cookie's) and `email_verified`.
4. The person is matched by `google_sub` (Google's permanent id). The first time, the verified Google email must be
   a person's work email; then the id is saved. A Snip account already linked to a different Google account is
   refused (409), never switched. Disabled and not-yet-active people are refused.
5. Admins still need an emailed code (`google_step`).

## Data in queues, tables and answers

- **Emails:** codes and one-time links travel through RabbitMQ sealed with Fernet (AES and HMAC), with a key derived
  from `JWT_SECRET` (HKDF). Only the worker opens them, right before rendering. The message shows only the template,
  the recipient and the person's id, and `email_log` never holds the open values.
- **Clicks:** the visitor's IP is saved only as HMAC-SHA256 with the server's secret (32 hex characters), enough to
  count unique visitors and no more.
- **Short links** only point at `http://` or `https://` addresses with a host, never with `user:password@` (which
  makes one site look like another) and never at another Snip short link.
- **API answers** default to `Cache-Control: no-store`. A bug answers 500 with a plain message; the traceback goes
  only to the log.
- **Logs:** Snip's own lines say who, what and why, never passwords, codes, tokens or secrets
  (`middleware/logs.py`), and record a request's path without its query string. uvicorn's access log is the
  exception: it writes the query string, so it keeps link tokens (below).

## Client IPs and proxies

The client IP keys the per-IP limits and the click's IP hash (`client_ip()` in `services/rate_limit.py`). The
socket address is used, unless it's one of `TRUSTED_PROXIES` (the Next.js server): then `X-Forwarded-For` is read
from the right, and the first address that isn't one of our proxies wins. The country header (`COUNTRY_HEADER`) is
also only read from them.

Next.js only fills `X-Forwarded-For` when it's missing; it doesn't add to it. So in production it must sit behind a
proxy that appends the real address (nginx, Caddy, a load balancer). Exposed directly, a visitor could send any
`X-Forwarded-For` and get around the per-IP limits (the per-email limits still hold). Locally this is how the load
lab acts as many visitors.

## Secrets: where they live

| Secret | Where | Note |
|---|---|---|
| `JWT_SECRET` | `.env` | the key behind CSRF values, code hashes, sealed emails, the Google cookie and IP hashes: [`config.md`](config.md) says what changing it breaks |
| Database passwords | `.env` (`DATABASE_URL`, `MIGRATIONS_DATABASE_URL`) | `snip_app`'s password is set by `python -m database.app_role`; Postgres keeps only its SCRAM hash |
| Redis, RabbitMQ and SMTP passwords | `.env` | |
| `GOOGLE_CLIENT_SECRET` | `.env` | |
| Snip's signing key | `keys/snip_signing_key.pem` | whoever has it can sign ID tokens as Snip |
| Snip Cloud client secrets | shown once, when made | only hashes are stored |
| XYZ's client secret and session secret | `xyz/.env.local` | [`xyz.md`](xyz.md) |
| Docker's secrets | Docker volumes, made per machine by `docker/make_secrets.py` | never in the repository or an image |
| Copies of `.env` | `backups/` | made before `.env` is rewritten; git-ignored like the rest |

Never print, log, paste or commit any of them, and never put one in a URL. Show key names, never values.

## Tests

| Area | Tests |
|---|---|
| Sign-in, codes, sessions, CSRF, resets | `tests/auth/test_sessions.py` |
| Sign-up and invites | `tests/auth/test_signup.py`, `tests/org/` |
| Login with Snip | `tests/auth/test_authorize.py`, `tests/auth/test_token.py`, `tests/auth/test_discovery.py` |
| Google | `tests/auth/test_google.py` |
| Row-level security | `tests/org/test_row_level_security.py` |
| Rate limits | `tests/test_rate_limits.py` |

Change anything here and run these, then update this page in the same change.
