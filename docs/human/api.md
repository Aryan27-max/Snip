# The API

Everything Snip does goes through one API: the web app is only a set of screens on top of it. This page explains
how to call it, who may call what, and each part in plain words, with examples. For every route, body and error
code, see [`../agent/api.md`](../agent/api.md), or open the running API's own docs at http://localhost:8000/docs.

## Calling it

- **Where:** the API listens on port 8000. The web app calls it as `/api/...` on port 3000 and passes the call on,
  so `http://localhost:3000/api/links` and `http://localhost:8000/links` are the same thing.
- **JSON** in and out, apart from files (CSV, QR images, reports), HTML pages, and the redirect itself.
- **Signing in** gives the browser two cookies: `snip_session`, the sign-in itself, which page scripts can't read;
  and `snip_csrf`, which they can. There are no API keys or bearer tokens for Snip's own API.
- **Every change** (POST, PUT, PATCH, DELETE) must also send the header `X-CSRF-Token` with the `snip_csrf`
  cookie's value. Another website can't read your cookies, so it can't forge that header.
- **Idempotency:** making a link or a report takes an optional `Idempotency-Key` header, a fresh random value per
  thing you mean to make. Sending the same request again with the same key gets the first answer back, and nothing
  is made twice. That makes a retry after a timeout safe.
- **Rate limits:** answers say how much is left (`RateLimit-Limit`, `RateLimit-Remaining`). Over the limit you get
  429 with `Retry-After`, the seconds to wait.

## Try it with curl

Sign in as a coordinator or a member (an admin would get an emailed code next), then make a link and look at it.
Replace the placeholders with your own values.

```bash
API=http://localhost:8000

# Sign in: Snip answers with the two cookies, which curl keeps in jar.txt
curl -s -c jar.txt -H 'Content-Type: application/json' \
  -d '{"email": "sam@example.com", "password": "YOUR_PASSWORD"}' $API/auth/login

# The CSRF value every change must send back
CSRF=$(awk '$6 == "snip_csrf" {print $7}' jar.txt)

# Who am I?
curl -s -b jar.txt $API/auth/me

# Make a link in workspace 1. The answer holds its id, code and short_url
curl -s -b jar.txt -H "X-CSRF-Token: $CSRF" -H "Idempotency-Key: $(uuidgen)" \
  -H 'Content-Type: application/json' \
  -d '{"workspace_id": 1, "destination": "https://example.com/spring", "alias": "spring-sale"}' $API/links

# Open it as a visitor would: prints "302 https://example.com/spring", and a click is counted
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' $API/spring-sale

# The link's clicks over the last 7 days (use the id from above)
curl -s -b jar.txt "$API/links/LINK_ID/stats?days=7"

# Sign out
curl -s -b jar.txt -X POST -H "X-CSRF-Token: $CSRF" $API/auth/logout
```

`curl -I` sends a HEAD request instead, which gets the same answer but never counts as a click.

## Errors

Every error has the same three parts:

```json
{"status_code": 404, "error": "LINK_NOT_FOUND", "message": "There's no such link, or you can't see it."}
```

`error` is a fixed code for programs to check; `message` is a sentence for people, and may change. The ones you'll
meet most:

| Answer | Means |
|---|---|
| 400 `VALIDATION_ERROR` | The body or the query is wrong; the message names the field |
| 401 `SESSION_MISSING`, `SESSION_ENDED` | Not signed in, or the session ended (12 hours, or 30 minutes idle) |
| 401 `INVALID_CREDENTIALS` | Wrong email or password. It's the same answer for an account that doesn't exist |
| 403 `CSRF_FAILED` | A change without the right `X-CSRF-Token` header |
| 403 `FORBIDDEN_ROLE` | Your role may not do this |
| 404 | Not found, or another company's: Snip never says which |
| 409 `ALREADY_EXISTS` | Two requests tried to make the same thing at once |
| 422 `IDEMPOTENCY_KEY_REUSED` | The same `Idempotency-Key` with a different body |
| 429 `TOO_MANY_REQUESTS` | A rate limit: wait the `Retry-After` seconds |
| 503 `DB_NOT_ACTIVE`, `RATE_LIMIT_UNAVAILABLE` | Postgres is down; or Redis is, so sign-in is refused for safety |

## Who may call what

The API checks every call against the person's role in the company. The web app hides what a role can't do, but
the API is what refuses it (403).

| May… | Admin | Coordinator | Member | Viewer |
|---|---|---|---|---|
| Invite and manage people; read the email and audit logs | yes | | | |
| Use Snip Cloud (apps that use Login with Snip) | yes | yes | | |
| Make workspaces and choose who's in them | | yes | | |
| Make links | | yes | yes | |
| Change, share and restore links | | any in a workspace they coordinate | their own | |
| Pick a custom code shorter than 4 characters | | yes | | |
| See workspaces, links and stats; ask for reports | | yes | yes | yes |

Admins don't see workspaces or links at all. Viewers see the links in their workspaces, and single links shared
with them. Inside a workspace, a person also has a workspace role, never higher than their company role, and
that role decides what they may do there.
The System health page is only for the admins of the company that runs Snip.

## The parts of the API

### Sign-up and sign-in

| Call | What it does |
|---|---|
| `POST /auth/signup`, then `POST /auth/signup/verify` | Start a company with your work email and a password, then confirm it with the emailed code. You become its admin |
| `POST /auth/login` | Email and password. Admins then confirm with an emailed code at `POST /auth/login/verify` |
| `POST /auth/code`, then `POST /auth/code/verify` | Sign in with an emailed code alone (not for admins) |
| `GET /auth/google/start`, `POST /auth/google/callback` | Sign in with Google, for people who already have an account |
| `POST /auth/forgot-password`, then `POST /auth/forgot-password/reset` | A reset code by email, then a new password. Every session of that person ends |
| `GET /auth/me` | Who you are, your company and your session |
| `POST /auth/logout`, `POST /auth/logout-everywhere` | Sign this browser out, or every browser |

Asking for a code or a reset gets the same answer whether or not the account exists, so nobody can find out who
has one.

### The company and its people (admins)

| Call | What it does |
|---|---|
| `POST /invites` | Invite someone by email: name, address on the company's domain, role, and how long the link works (24, 48 or 168 hours) |
| `GET /users` | Everyone, with their state: active, invited, invite expired, revoked, disabled |
| `POST /users/{id}/resend`, `…/revoke`, `…/invite-again` | Manage an invite. A resent link replaces the old one |
| `POST /users/{id}/disable`, `…/enable` | Disabling ends every session of that person at once |
| `POST /users/{id}/role` | Make someone a coordinator, member or viewer |
| `POST /users/{id}/reset-link` | Email them a "choose a new password" link, valid 30 minutes |

### Workspaces

A workspace groups links for one team or campaign, and says who may see and change them.

| Call | What it does |
|---|---|
| `GET /workspaces` | Your workspaces (a coordinator sees every one) |
| `POST /workspaces` | Make one, with its first people (coordinators only) |
| `POST /workspaces/{id}/members` | Add someone as coordinator, member or viewer of this workspace |
| `POST /workspaces/{id}/archive`, `…/restore` | Archive it (no new links, edits or shares) or bring it back |

### Links

| Call | What it does |
|---|---|
| `POST /links` | Make a short link: workspace, destination, and an optional custom code, title and tags |
| `GET /links` | The links you may see: filter by workspace, search, tag, mine, or Trash |
| `GET /links/{id}` | One link, with who it's shared with and its history of changes |
| `PATCH /links/{id}` | Change its destination, title or tags. The very next click goes to the new place; the code never changes |
| `DELETE /links/{id}`, `POST /links/{id}/restore` | Move it to Trash (it stops working now, and is erased after 30 days), or bring it back |
| `GET /links/{id}/stats` | Clicks per day, where they came from, devices, countries, unique visitors and bots |
| `GET /links/{id}/qr.png`, `qr.svg` | The QR code. It holds the short link, never the destination, so it keeps working after an edit |
| `POST /links/{id}/test-redirect` | Snip follows the link itself and says what a visitor would get |
| `POST /links/{id}/shares`, `GET /links/shared` | Share one link with a Viewer until an end date; a Viewer's list of shared links |
| `GET /links/export.csv`, `GET /links/{id}/clicks.csv` | The list, or one link's clicks, as CSV |

### Notifications and reports

| Call | What it does |
|---|---|
| `GET /notifications` | Your notices, newest first, with the unread count |
| `GET /notifications/prefs`, `PUT /notifications/prefs` | For each kind of notice: in the app, by email, or both |
| `POST /reports` | Ask for a click, links or shared-links report as PDF or CSV. It answers `202` at once and is built in the background |
| `GET /reports` | Your reports and how far each has got: queued, running, ready or failed |
| `GET /reports/{id}/download` | The file, for 7 days |

### Admin pages

| Call | What it does |
|---|---|
| `GET /admin/emails`, `POST /admin/emails/{id}/retry` | The Email log: every email Snip tried to send, and how it went. Retry puts a failed one back in the queue |
| `GET /admin/audit` | The Audit log: who did what, and when. Nothing in it can be changed or deleted |
| `GET /admin/system-health` | Every queue's numbers and warnings, for the company that runs Snip |

### Login with Snip

Snip Cloud is where a company registers its apps (`/cloud/projects`: the app's name, the addresses Snip may send
people back to, and who may sign in). The sign-in itself is standard OpenID Connect, so any OIDC library can use
it. Every app finds the addresses in Snip's discovery document:

```bash
curl -s http://localhost:3000/api/.well-known/openid-configuration
```

| Call | What it does |
|---|---|
| `GET /.well-known/openid-configuration` | The discovery document: where everything is, and what Snip supports |
| `GET /.well-known/jwks.json` | Snip's public keys, to check an ID token's signature |
| `/oauth/authorize` (a page) | The person signs in and presses Allow. Snip sends the browser back to the app with a one-time code |
| `POST /oauth/token` | The app's server swaps that code for an ID token |

The swap is a form post from the app's server, never from a browser, because it carries the app's secret:

```bash
curl -s http://localhost:3000/api/oauth/token \
  -d grant_type=authorization_code -d code=THE_CODE \
  -d redirect_uri=http://localhost:3002/login/snip -d code_verifier=THE_PKCE_VERIFIER \
  -d client_id=YOUR_CLIENT_ID -d client_secret=YOUR_CLIENT_SECRET
# → {"id_token": "eyJ…", "expires_in": 600, "scope": "openid email profile"}
```

The code works once, for 60 seconds. The ID token is all Snip hands out: there are no access or refresh tokens.
Its errors use OAuth's own shape, `{"error": "invalid_grant", "error_description": "…"}`, because OAuth libraries
expect it.

### The redirect and health

| Call | What it does |
|---|---|
| `GET /{code}` | The public short link: a 302 to the destination. A link in Trash answers 410, an unknown one 404 |
| `GET /{code}+` | A preview page instead: where the link goes and who made it |
| `GET /health` | Whether every part is up, and how much work waits in each queue |
