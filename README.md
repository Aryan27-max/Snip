# Snip — Alpha Authentication

Multi-tenant authentication for **Snip**, built with FastAPI, Postgres and Next.js.
A company's first admin signs up with a work email (its domain becomes the company's), invites the team with
magic links, and everyone signs in with a password, an emailed one-time code, or Google (admins always need a
password and a code). Signed-in browsers hold a server-side session in an httpOnly cookie. Snip is also an **OpenID Connect provider**: other apps can offer
"Login with Snip", registered through the Snip Cloud console. `xyz/` is a small example app that uses it.

## Features

- **Companies by email domain**: one company per domain, with four roles: Admin, Coordinator, Member and Viewer
- **Admin sign-up**: work email + password, confirmed with an emailed code; free providers (gmail.com…) refused
- **Invites by magic link**: only to the company's own domain; single-use, hashed links that last 24 h, 48 h or 7 days,
  an optional personal note, and a live email preview. Opening the link and setting a password signs you in
- **Users console**: five statuses (Active, Invite sent, Invite expired, Invite revoked, Disabled); resend (5 a day),
  revoke, invite again, change role, send a reset link, disable (signed out everywhere, nothing deleted) and enable.
  A link that no longer works says why: used, revoked, expired, replaced or account disabled
- **Sign-in**: password or an emailed code; admins need both. Generic errors, so the form can't reveal who has an account
- **Sessions**: a `sessions` row per browser, its secret only in an httpOnly SameSite=Lax cookie (stored hashed),
  a CSRF header on every change, 12-hour hard end, 30-minute idle end, sign out everywhere
- **Codes**: 10 minutes, 5 tries, one purpose each (sign-up, sign-in, second step, reset), stored as HMACs
- **Passwords**: 12+ characters, refused if common, breached-looking or containing your name or company
  (optional Have I Been Pwned check); bcrypt-hashed
- **Forgot password**: by emailed code, or a 30-minute link an admin sends; either signs you out everywhere
- **Sign in with Google**: OIDC authorization code flow with PKCE, state and nonce
- **Rate limits**: sign-in, code requests and forgot password 5 per 15 min per email and 20 per IP; signed-in
  calls 120 a minute per user; redirects 300 a minute per IP. A sliding window: a check counts the last 60 s
  (this minute's counter plus the part of the previous minute's still inside them), so a burst at :59 is still
  remembered at :00. Counted in Redis (`INCR` + `GET`, one pipeline) or, for the load test, in the Postgres
  table `rate_limits` (one statement). `RateLimit-*` and `Retry-After` headers; sign-in fails closed and
  redirects fail open if the counter store is down or too slow, and every check let through unchecked is
  counted on `/health` (`limit_checks_skipped`) and logged once a second
- **Row-level security**: the app connects as `snip_app`, an ordinary Postgres role (no superuser, no
  `BYPASSRLS`). Every table with company data carries `company_id` and has forced policies: you see only your
  company, your own sessions and codes (admins see the company's), and only admins/coordinators change Snip Cloud.
  Each transaction gets `snip.company_id`, `snip.user_id` and `snip.role` (`database/tenant.py`); with none set,
  every table looks empty. A bug that forgets a `WHERE company_id = …` still can't leak another company's rows
- **Workspaces**: coordinators create workspaces (name, description, first people) and archive or restore them;
  they add active people as Member or Viewer, never above their company role. Coordinators see every workspace
  in the company and manage the ones they coordinate; members and viewers see only theirs. When an admin lowers
  someone's company role, their workspace roles come down with it, and a workspace left without a coordinator
  can be taken over by another coordinator. Postgres policies enforce the same rules
- **Links**: members and coordinators create short links in their workspaces: a random 7-character code or a
  custom alias (4+ characters; 1–3 only for coordinators). Codes are unique across all companies and
  case-blind, so `Sale` and `sale` can't both exist. Members edit and delete their own links; coordinators any
  link in workspaces they coordinate, and can hand a link to someone else. The short code never changes.
  Deleting moves a link to Trash for 30 days (restorable, then erased by the worker). Every change is logged,
  and the history is shown to the owner and coordinators. Postgres policies enforce the same rules
- **Public redirect**: `GET /<code>` answers `302 Found` to the destination (never 301, so edits apply at once
  and every click reaches us). Codes match whatever the case. An unknown code gets a 404 page, a link in Trash
  a 410 page, and `/<code>+` a preview page showing where it goes and which company made it. Every click is
  saved with its time, source (Instagram, Google, a site, or direct), device and a keyed hash of the IP, never
  the IP itself; link-preview bots are marked, HEAD requests aren't counted. 300 requests a minute per IP and
  5,000 per link, then 429 with `Retry-After`. If a click can't be saved, the visitor is still sent on
- **QR codes and "Test the redirect"**: every link has a QR code (print-size PNG and SVG) that holds the short
  link, not the destination, so printed posters keep working after an edit, and a scan is a normal click.
  "Test the redirect" shows what the server does for a link, step by step with timings (rate-limit counters,
  Redis cache or Postgres, the 302, whether the destination answers and its page title), and counts nothing.
  Snip's server opens the destination for that last step, so it never opens private, local or reserved
  addresses (cloud metadata, localhost, 10.x …), connects only to the address it checked (no DNS rebinding),
  checks every redirect hop, uses ports 80/443 only, and allows 10 tests a minute per person
- **Stats and sharing**: each link shows clicks, unique visitors and its top source, plus clicks per day (in the
  reader's time zone), sources, devices and countries; bots are never counted. Lists show clicks in the last 30
  days. Coordinators, members and viewers export CSV: a link's clicks, the Links page, "Shared with me". The
  owner or a coordinator can share one link with an active Viewer until an end date (7, 30 or 90 days; at most a
  year). The Viewer then sees that link and its stats, nothing else in its workspace, on a "Shared with me" page.
  An ended share stops working by itself. When a link goes over 5,000 clicks a minute, its workspace's
  coordinators see an alert on the Links page and the link's page
- **Role-based access**: one permission matrix (`middleware/permissions.py`), mirrored in the UI and checked by tests
- **Login with Snip (OIDC provider)**: discovery, JWKS, authorize page with consent, token endpoint, RS256 ID tokens
- **Snip Cloud**: register apps, rotate the client secret, manage redirect URIs and members
- **Uniform errors**: every failure is `{status_code, error, message}`

## Architecture

```mermaid
flowchart LR
    B["Browser"] --> FE["Snip frontend<br/>Next.js :3000"]
    FE -- "/api/* rewrite" --> API["FastAPI :8000"]
    V["Visitor"] -- "GET /code → 302" --> API
    API --> DB[("Postgres<br/>alpha_auth")]
    API --> R[("Redis")]
    WK["Worker<br/>python -m worker"] --> R
    WK --> DB
    API -- SMTP --> MP["Mailpit :1025 / :8025"]
    API -- "OIDC" --> G["Google"]
    API -. "signs ID tokens" .-> K[["keys/ RSA key"]]
    X["XYZ app<br/>Next.js :3002"] -- "authorize redirect" --> FE
    X -- "token, JWKS" --> API
    N["ngrok (optional)"] --> FE
```

The backend is layered: `routes/` checks input and replies, `services/` holds the logic, `database/` holds the
models, and `middleware/` handles auth, errors and logging. Schema changes live in `alembic/versions/`.

## Flows

### Sign-in and sessions

```mermaid
sequenceDiagram
    actor U as User
    participant FE as Frontend
    participant API as FastAPI
    participant DB as Postgres
    participant M as Mailpit
    U->>FE: work email + password
    FE->>API: POST /auth/login
    API->>API: check password (bcrypt; a decoy hash when there's no account)
    alt member, coordinator or viewer
        API->>DB: new sessions row (SHA-256 of the secret)
        API-->>FE: Set-Cookie snip_session (httpOnly) + snip_csrf
    else admin
        API->>M: 6-digit code (purpose second_step, stored as HMAC)
        U->>FE: code
        FE->>API: POST /auth/login/verify
        API->>DB: new sessions row
        API-->>FE: Set-Cookie snip_session + snip_csrf
    end
    FE->>API: POST /anything (cookie + X-CSRF-Token)
```

Or sign in with only a code (`POST /auth/code`, then `/auth/code/verify`), except admins.

### Opening a short link

```mermaid
sequenceDiagram
    actor V as Visitor
    participant API as FastAPI
    participant R as Redis
    participant DB as Postgres
    participant WK as Worker
    V->>API: GET /diwali-mix
    API->>R: count the IP and the code (one round trip)
    alt over 300/min per IP or 5,000/min per link
        API-->>V: 429 page + Retry-After
    end
    API->>R: cached answer for "diwali-mix"?
    opt not cached
        API->>DB: snip_link_by_code('diwali-mix')
        API->>R: save the answer (only if the link didn't change meanwhile)
    end
    alt unknown or in Trash
        API-->>V: 404 page / 410 page
    else live
        API->>R: XADD the click to clicks:queue
        API-->>V: 302 Location: destination
        WK->>R: read clicks in batches of 500
        WK->>DB: INSERT … ON CONFLICT DO NOTHING, then XACK
    end
```

With `REDIRECT_MODE=postgres` (the PRD's Module 2 load lab) Redis is left out: the lookup and the click's
`INSERT` both happen in Postgres during the request. In `redis` mode, if Redis fails or takes over 100 ms, the
redirect quietly uses Postgres instead. Editing, deleting or restoring a link clears its cached answer, so the
very next click sees the change.

### Sign-up and onboarding

```mermaid
flowchart LR
    A["Admin signs up<br/>POST /auth/signup"] --> C["6-digit code emailed<br/>(stored hashed)"]
    C --> V["Confirm code<br/>POST /auth/signup/verify"]
    V --> I["Admin invites teammate<br/>POST /invites (company domain only)"]
    I --> L["Invite link emailed<br/>(token stored hashed)"]
    L --> P["Set password<br/>POST /auth/activate"]
    P --> S["Sign in with the work email"]
```

### Login with Snip (authorization code + PKCE)

```mermaid
sequenceDiagram
    actor U as User
    participant X as XYZ app
    participant S as Snip
    X->>X: make state, nonce, PKCE verifier
    X->>S: redirect to /oauth/authorize (challenge S256)
    U->>S: sign in, Allow
    S-->>X: redirect /login/snip?code&state
    X->>X: check state
    X->>S: POST /api/oauth/token (code, secret, verifier)
    S->>S: check secret, PKCE, single-use code
    S-->>X: RS256 ID token
    X->>S: GET JWKS (cached)
    X->>X: verify signature, iss, aud, exp, nonce
    X-->>U: signed in
```

## Quick start

Requirements: Python 3.12+, Node 22.18+, Postgres 16+, Redis 7+, [Mailpit](https://mailpit.axllent.org/).

```bash
# Backend
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env               # fill in MIGRATIONS_DATABASE_URL (the owner), JWT_SECRET, REDIS_URL, Google keys
.venv/bin/alembic upgrade head
.venv/bin/python -m database.app_role      # once: gives snip_app a password and points DATABASE_URL at it
.venv/bin/uvicorn main:app --reload --no-proxy-headers   # http://localhost:8000/docs
.venv/bin/python -m worker                 # background jobs (second terminal)

# Frontend
cd frontend && npm install && npm run dev  # http://localhost:3000

# Example app (optional)
cd xyz && cp .env.example .env.local && npm install && npm run dev   # http://localhost:3002
```

Redis must require a password and listen on `127.0.0.1` only (`requirepass` and `bind` in `redis.conf`).
`--no-proxy-headers` leaves `X-Forwarded-For` to Snip, which reads it only from `TRUSTED_PROXIES`. Without the
flag, uvicorn swaps the address of a proxy on 127.0.0.1 for the visitor's first, so Snip can't tell the request
came through its proxy, and `COUNTRY_HEADER` is ignored. IP limits work either way.
`GET /health` reports Postgres, Redis, whether the worker is running, and whether row-level security applies (it says so if the app is connected as a superuser). It also shows the redirect mode, how many clicks are waiting in the queue for the worker, and how many clicks couldn't be saved since the API started, and how many rate-limit checks were let through unchecked or refused because the counter store didn't answer in time. Mail is caught by Mailpit at http://localhost:8025. For "Login with Snip", create a project in Snip Cloud
(`/cloud`), add the redirect URI `http://localhost:3002/login/snip`, and put the client ID and secret in
`xyz/.env.local`. `SNIP_ISSUER` must equal `APP_BASE_URL` + `/api`.

## Run it with Docker

One command starts everything: Postgres, Redis, Mailpit, the API, the worker and the web app.

```bash
docker compose up --build          # http://localhost:3000 · API http://localhost:8000 · mail http://localhost:8025
docker compose down                # stop (data is kept)
docker compose down -v             # stop and erase the database and the secrets
```

No `.env` is needed, and no secret is in the repository or an image. On the first start, the `setup`
container makes a database owner password, the `snip_app` password, `JWT_SECRET` and the OIDC signing key
into Docker volumes (`docker/make_secrets.py`). `migrate` then upgrades the database and gives `snip_app`
its password, sending Postgres only the hash. The API and the worker connect as `snip_app` and never see
the owner's password. Ports are bound to `127.0.0.1` only. Postgres and Redis aren't published at all.
The containers run as non-root users.

To run beside a local dev setup that already uses 8000/3000/8025:
`SNIP_API_PORT=8001 SNIP_WEB_PORT=3001 SNIP_MAIL_PORT=8026 docker compose up --build`. For Module 2 as the PRD
describes it, with Postgres only on the redirect path: `REDIRECT_MODE=postgres RATE_LIMIT_BACKEND=postgres docker compose up`.

## Configuration

All settings come from `.env` (see `.env.example`). The main ones:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection (asyncpg) as `snip_app`, the app's role; row-level security applies |
| `MIGRATIONS_DATABASE_URL` | the tables' owner, for Alembic and backups (defaults to `DATABASE_URL`) |
| `JWT_SECRET` | Key for code HMACs and CSRF values |
| `SESSION_HOURS`, `SESSION_IDLE_MINUTES` | Session hard end (12 h) and idle end (30 min) |
| `PWNED_PASSWORDS_CHECK` | Also check new passwords against Have I Been Pwned |
| `REDIS_URL` | Redis: rate limits, short-link cache, click queue |
| `RATE_LIMIT_BACKEND` | `redis` (default) or `postgres`: where the rate-limit counters live |
| `RATE_LIMIT_TIMEOUT_MS` | A counter check slower than this (100 ms) counts as failed |
| `TRUSTED_PROXIES` | Addresses allowed to set the client IP with `X-Forwarded-For` (the Next.js proxy) |
| `REDIRECT_MODE` | `redis` (default: cached lookups, clicks queued for the worker) or `postgres` (Module 2: everything in Postgres) |
| `REDIS_TIMEOUT_MS` | A redirect cache or click-queue call slower than this (100 ms) falls back to Postgres |
| `REDIS_MAX_CONNECTIONS`, `REDIS_POOL_WAIT_MS` | Redis connections per API process (500), and how long a request waits for a free one (100 ms) |
| `COUNTRY_HEADER` | Header your proxy puts the visitor's country in, e.g. `CF-IPCountry` (empty: no country) |
| `DB_POOL_SIZE` | Postgres connections per API process (20); request 21 waits for a free one |
| `SMTP_*` | Outgoing mail (Mailpit locally) |
| `OTP_*`, `RESET_*`, `INVITE_*` | Code and link lifetimes, attempts and cooldowns |
| `APP_BASE_URL` | Public address; links in emails and the OIDC issuer |
| `SHORT_LINK_BASE_URL` | Address short links are shown with, e.g. `http://localhost:8000/dw` |
| `TRASH_DAYS` | Days a deleted link stays in Trash before it's erased (30) |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Sign in with Google |

`.env`, `keys/` and `backups/` are git-ignored.

## Project layout

```text
main.py, config.py     app setup and settings
worker.py              background jobs (heartbeat, saving queued clicks, clean-up of ended sessions, codes and
                       old Trash)
routes/                API endpoints (auth, invites, companies, users, workspaces, links, password, google, oidc,
                       cloud, oauth), link stats and CSV, link sharing, QR codes and the redirect test, and,
                       registered last, the public redirect /{code}
services/              logic: sessions, codes, passwords, magic links, short-link rules, the redirect's lookup
                       and cache, clicks and their queue, stats and CSV, limit alerts, QR codes, the destination
                       check, mail, Google OIDC, signing keys, OAuth
database/              Postgres engine, models, tenant context for RLS, app-role setup, Redis client
middleware/            auth (hashing, session check, roles), errors, logging
alembic/versions/      migrations 0001–0015
templates/             email pages, link pages, and the short-link pages (404, 410, 429, preview)
tests/                 pytest suite (throwaway database per run)
e2e/                   Playwright tests of the main flows, run against docker compose
loadtest/              the Module 2 load test: load generator, Postgres monitor, runs, report.html
docker/                container start-up: secrets, entrypoint, the snip_app password
Dockerfile, docker-compose.yml   the API image (also used by the worker) and the whole stack
frontend/              Snip web app (Next.js, own Dockerfile)
xyz/                   example app using Login with Snip
```

## Tests

```bash
.venv/bin/pytest          # backend: temporary Postgres database, Redis database 15
cd xyz && npm test        # XYZ: ID token and signed-cookie checks
```

The suites focus on attacks: wrong redirect URIs, PKCE mismatch, reused or expired codes, other companies' data,
forged tokens and cookies. The app's side of the backend tests logs in as a throwaway member of `snip_app`, so
every request runs under the same row-level security as in real life; `tests/test_row_level_security.py` also
runs plain SQL as `snip_app` to prove the database refuses cross-company reads and writes on its own.

### End-to-end (Playwright)

```bash
INVITE_RESEND_SECONDS=1 docker compose up --build -d
cd e2e && npm install && npx playwright install chromium && npx playwright test
```

The tests use a real browser against the stack: they sign up a company with the emailed code (read from Mailpit),
invite a coordinator, check that resending kills the old invite link, then activate with a new password. They also
create a workspace and a short link, check that it redirects with 302, sign out, and sign back in. Each run uses a
new made-up domain, so it can be repeated on the same stack. For other ports, set `SNIP_WEB`, `SNIP_API` and `SNIP_MAIL`.

### Load test (Module 2)

```bash
.venv/bin/python loadtest/env.py .venv/bin/python loadtest/seed.py    # throwaway database snip_load, 1,000 links
# API on 8001 with 4 workers (see loadtest/run_all.sh for the exact command), then:
sh loadtest/run_all.sh postgres && .venv/bin/python loadtest/report.py   # → loadtest/report.html
```

`loadtest/env.py` points everything at the throwaway database `snip_load` and Redis database 14, and refuses
anything else. Each run starts by emptying `rate_limits` and `clicks`. The report has p50/p95, requests per
second, DB connections, row-lock waits and dead tuples at 4 load levels, the hot-row and burst runs, and the
answers to Q1–Q5.
