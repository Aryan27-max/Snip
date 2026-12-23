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
  Deleting moves a link to Trash for 30 days (restorable, then erased by a delayed message). Every change is logged,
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
- **Message brokers (Module 4 foundations)**: Kafka carries the click stream; RabbitMQ carries background work
  (emails, in-app notifications, the audit log, reports, delayed jobs). Every message has one envelope
  (`event_id` as a ULID, `type`, `company_id`, `occurred_at`, `payload`). Exchanges, queues, retry queues,
  dead-letter queues and Kafka topics are declared in code at start-up. Consumers do each event's work once,
  however often it's delivered (`processed_events`, committed with the work); a failing message is retried
  on a schedule, then parked in `<queue>.dlq` with the reason
- **Emails through RabbitMQ**: the API queues every email (sign-in codes and resets at priority 9, invites 5,
  digests 1) and answers at once; the worker renders and sends it over SMTP, retrying temporary failures at
  +10 s, +1 min and +10 min, and sending permanent ones (5xx, an expired code) straight to `email.send.dlq`.
  Codes and one-time links travel encrypted inside the message and are never stored in the log. Admins see
  every attempt on the **Email log** page (attempt n/4, the mail server's last answer, next try) and can
  Retry a failed email; it's delivered once, even if it was retried twice. If RabbitMQ is down, emails are
  sent directly, as before
- **Idempotency-Key**: `POST /links` accepts an `Idempotency-Key` header. Sending the same request again with the
  same key within 24 hours returns the first link (header `Idempotent-Replayed: true`) and creates nothing; the
  same key with a different body is refused (422). The key is saved in the same transaction as the link, so
  two requests racing with one key still make one link. The New link form sends one with every Create
- **Delayed jobs (no cron)**: moving a link to Trash sends a RabbitMQ message that waits 30 days, then erases
  the link, unless it was restored (or trashed again) in the meantime. Sharing a link sends a `share.expiring`
  reminder for one day before the share ends, and an invite sends `invite.expiring` for 6 hours before it
  ends; both wait on a ladder of fixed-wait queues (1 d, 1 h, 10 min, 1 min, 10 s, 1 s) and are checked when
  they arrive, so a changed share or a resent, revoked or accepted invite sends nothing. They reach people as
  notifications (below). The jobs go out through the outbox, so RabbitMQ being down only delays them; if an
  erase message still never arrives, the clean-up job erases the link a day after its 30 days
- **Events, notifications and the audit log**: every change worth telling (a link created, changed, moved to
  Trash, restored, shared or unshared; a user invited, disabled, enabled or given another role; a password
  reset asked for; a link over its click limit) is saved as an event in the `outbox` table in the same
  transaction as the change. The worker's relay sends it to RabbitMQ within a second, so a crash between the
  commit and the publish loses nothing, and the request never waits on RabbitMQ. Listeners are just queues
  bound to event types. The notification worker tells the people concerned (the Viewer a link was shared with;
  a link's owner when someone else changes it; coordinators when someone is disabled; the admin whose invite is
  about to expire …) on a **Notifications** page with an unread count and Mark all as read, and by email if
  they chose: each person picks in-app and/or email per kind, while sign-in codes and password resets are
  always emailed. The audit worker writes one row per event to an append-only **Audit log** that admins read.
  The same event delivered twice still makes one notice, one email and one audit row
- **Reports**: coordinators, members and viewers ask for a click report (a PDF with a chart and tables, or a CSV
  with every click) for one workspace or all of theirs, over up to a year of days counted in their time zone.
  `POST /reports` answers 202 at once; the worker builds it in the background, and the **Reports** page shows its
  place in line and its progress (queued → running → ready). The person is told in-app and, if they ticked it,
  by a bulk email; the download works for 7 days. A failing build is tried 4 times (now, +30 s, +2 min,
  +10 min), then the report is failed with the reason and its message waits in `reports.build.dlq`; Try again
  asks anew. "Repeat every Monday 08:00" makes the week before's report each Monday. A report holds only what
  its person can see (a viewer: the links shared with them), and links in Trash are left out. Export CSV on the
  Links and "Shared with me" pages goes through the same pipeline
- **System health**: an admin page with every queue (ready, unacked, consumers, messages in and acked per second,
  retrying, dead letters, state), the totals, and a chart of the click queue's last hour. RabbitMQ's numbers come
  from its management API, the clicks' from Kafka (here clicks run on Kafka, not on a RabbitMQ queue). A dead
  letter, or a queue that keeps growing for 5 minutes, shows a warning and tells the admins in-app and by email.
  The page shows every company's traffic together, so only the admins of the company that runs Snip
  (`OPS_COMPANY_DOMAIN`) see it; every other company's admins don't
- **Role-based access**: one permission matrix (`middleware/permissions.py`), mirrored in the UI and checked by tests
- **Login with Snip (OIDC provider)**: discovery, JWKS, authorize page with consent, token endpoint, RS256 ID tokens
- **Snip Cloud**: register apps, rotate the client secret, manage redirect URIs and members
- **Uniform errors**: every failure is `{status_code, error, message}`. No browser keeps an API answer
  (`Cache-Control: no-store`) unless its route says otherwise, so one person's answers never reach the next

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
    API --> KF[("Kafka<br/>clicks")]
    API --> MQ[("RabbitMQ<br/>work and wait queues")]
    KF --> WK
    MQ --> WK
    WK -. "outbox relay; reminder: next wait step" .-> MQ
    WK -- SMTP --> MP["Mailpit :1025 / :8025"]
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
    participant K as Kafka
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
        API->>K: click.recorded (ULID event_id), wait for the ack
        API-->>V: 302 Location: destination
        WK->>K: read up to 200 clicks
        WK->>DB: one INSERT … ON CONFLICT (event_id) DO NOTHING, COMMIT
        WK->>K: commit the offset (only now)
    end
```

With `REDIRECT_MODE=postgres` (the PRD's Module 2 load lab) Redis is left out: the lookup and the click's
`INSERT` both happen in Postgres during the request. In `redis` mode, if Redis fails or takes over 100 ms, the
lookup quietly uses Postgres instead. If Kafka is down or takes over 200 ms, the click waits in the API's buffer
(up to 20,000 per API process, about 28 MB, sent again every second); only a full buffer loses a click, and
`/health` counts it. Kafka counts as down after an error or 3 slow sends in a row; redirects then skip it until
the buffer's resend gets through, so no visitor waits on a Kafka that's down. A click read
twice (the worker died after saving but before committing its offset, or the topic is replayed) is saved once,
because `clicks.event_id` is unique. Editing, deleting or restoring a link clears its cached answer, so the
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

Requirements: Python 3.12+, Node 22.18+, Postgres 16+, Redis 7+, RabbitMQ 4+, Kafka 4+ (KRaft),
[Mailpit](https://mailpit.axllent.org/).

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
RabbitMQ and Kafka also listen on `127.0.0.1` only. RabbitMQ gets its own user and two vhosts, `snip` and
`snip_test` (for the tests); the built-in `guest` account isn't used:

```bash
brew install rabbitmq kafka && brew services start rabbitmq && brew services start kafka
rabbitmqctl add_vhost snip && rabbitmqctl add_vhost snip_test
rabbitmqctl add_user snip '<a long random password>' && rabbitmqctl set_user_tags snip monitoring
rabbitmqctl set_permissions -p snip snip '.*' '.*' '.*' && rabbitmqctl set_permissions -p snip_test snip '.*' '.*' '.*'
```

Then put `RABBITMQ_URL` and `KAFKA_BOOTSTRAP_SERVERS` in `.env`. In Kafka's `server.properties`, set
`listeners=PLAINTEXT://127.0.0.1:9092,CONTROLLER://127.0.0.1:9093` and `auto.create.topics.enable=false`:
Snip creates its topics itself. RabbitMQ's management UI is at http://localhost:15672.
`--no-proxy-headers` leaves `X-Forwarded-For` to Snip, which reads it only from `TRUSTED_PROXIES`. Without the
flag, uvicorn swaps the address of a proxy on 127.0.0.1 for the visitor's first, so Snip can't tell the request
came through its proxy, and `COUNTRY_HEADER` is ignored. IP limits work either way.
`GET /health` reports Postgres, Redis, RabbitMQ, Kafka, whether the worker is running, and whether row-level security applies (it says so if the app is connected as a superuser). It also shows the redirect mode, how many clicks are waiting in Kafka for the worker (`click_queue`), how many the API is holding while Kafka is down (`click_buffer`), and how many clicks couldn't be saved since the API started, and how many rate-limit checks were let through unchecked or refused because the counter store didn't answer in time. Mail is caught by Mailpit at http://localhost:8025. For "Login with Snip", create a project in Snip Cloud
(`/cloud`), add the redirect URI `http://localhost:3002/login/snip`, and put the client ID and secret in
`xyz/.env.local`. `SNIP_ISSUER` must equal `APP_BASE_URL` + `/api`.

## Run it with Docker

One command starts everything: Postgres, Redis, RabbitMQ, Kafka, Mailpit, the API, the worker and the web app.

```bash
docker compose up --build          # http://localhost:3000 · API http://localhost:8000 · mail http://localhost:8025
docker compose down                # stop (data is kept)
docker compose down -v             # stop and erase the database and the secrets
```

No `.env` is needed, and no secret is in the repository or an image. On the first start, the `setup`
container makes a database owner password, the `snip_app` password, `JWT_SECRET` and the OIDC signing key
and RabbitMQ's password into Docker volumes (`docker/make_secrets.py`). `migrate` then upgrades the database and gives `snip_app`
its password, sending Postgres only the hash. The API and the worker connect as `snip_app` and never see
the owner's password. Ports are bound to `127.0.0.1` only. Postgres, Redis, Kafka and RabbitMQ's AMQP port aren't published
at all; RabbitMQ's management UI is on http://localhost:15672.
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
| `REDIS_URL` | Redis: rate limits and the short-link cache |
| `RATE_LIMIT_BACKEND` | `redis` (default) or `postgres`: where the rate-limit counters live |
| `RATE_LIMIT_TIMEOUT_MS` | A counter check slower than this (100 ms) counts as failed |
| `TRUSTED_PROXIES` | Addresses allowed to set the client IP with `X-Forwarded-For` (the Next.js proxy) |
| `REDIRECT_MODE` | `redis` (default: cached lookups, clicks through Kafka to the worker) or `postgres` (Module 2: everything in Postgres) |
| `KAFKA_SEND_TIMEOUT_MS`, `CLICK_BUFFER_SIZE`, `KAFKA_SLOW_SENDS_IN_A_ROW`, `KAFKA_RETRY_SECONDS` | How long a redirect waits for Kafka (200 ms), how many clicks each API process buffers while Kafka is down (20,000), how many slow sends in a row mark Kafka down (3), and how long redirects then skip it (5 s, started again by each failed resend) |
| `CLICK_BATCH` | Clicks the worker saves per INSERT (200) |
| `REDIS_TIMEOUT_MS` | A redirect cache or click-queue call slower than this (100 ms) falls back to Postgres |
| `REDIS_MAX_CONNECTIONS`, `REDIS_POOL_WAIT_MS` | Redis connections per API process (500), and how long a request waits for a free one (100 ms) |
| `RABBITMQ_URL` | RabbitMQ (user, password, vhost `snip`): emails, notifications, audit, reports, delayed jobs |
| `KAFKA_BOOTSTRAP_SERVERS` | Kafka broker address: the click stream |
| `KAFKA_TOPIC_PREFIX` | Put in front of every Kafka topic name (the tests use `snip-test-`) |
| `BROKER_TIMEOUT_SECONDS` | How long RabbitMQ or Kafka gets to answer before it counts as unreachable (3) |
| `PROCESSED_EVENTS_DAYS` | How long consumers remember which events they've handled (30) |
| `COUNTRY_HEADER` | Header your proxy puts the visitor's country in, e.g. `CF-IPCountry` (empty: no country) |
| `DB_POOL_SIZE` | Postgres connections per API process (20); request 21 waits for a free one |
| `SMTP_*` | Outgoing mail (Mailpit locally); `SMTP_TIMEOUT_SECONDS` gives one send 10 s |
| `EMAIL_PREFETCH` | Emails the worker takes from RabbitMQ at a time (1, so a sign-in code is never behind bulk mail it already took) |
| `RABBIT_RETRY_SECONDS` | After RabbitMQ fails, the API skips it for this long (30) and sends emails directly |
| `IDEMPOTENCY_HOURS` | How long an `Idempotency-Key` on `POST /links` is remembered (24) |
| `TRASH_ERASE_SECONDS` | How long a Trash link's erase message waits (`TRASH_DAYS`, 30 days; the tests use 2 s). At most 10 years: RabbitMQ refuses a longer wait |
| `TRASH_BACKSTOP_HOURS` | If that message never arrived, the clean-up job erases the link this long after its 30 days (24) |
| `SHARE_REMINDER_HOURS`, `INVITE_REMINDER_HOURS` | When `share.expiring` and `invite.expiring` go out: this long before the end (24, 6) |
| `OUTBOX_RELAY_SECONDS` | How often the worker's relay sends the outbox's waiting events to RabbitMQ (0.5) |
| `OUTBOX_KEEP_DAYS` | Sent outbox rows are deleted after this many days (7); unsent ones always stay |
| `REPORTS_DIR` | Folder the worker writes report files to and the API downloads them from (`report_files/` here, a shared volume in Docker) |
| `REPORT_LINK_DAYS`, `REPORTS_KEEP_DAYS` | A ready report downloads for 7 days; its row stays on the Reports page for 30 |
| `REPORTS_WAITING_MAX` | Reports one person may have waiting or being built at once (5) |
| `REPORT_MAX_DAYS`, `REPORT_CSV_MAX_ROWS` | The most days one report covers (366) and the most rows one CSV holds (500,000) |
| `REPORT_SCHEDULE_SECONDS` | How often the worker looks for Monday reports that are due (60) |
| `OPS_COMPANY_DOMAIN` | The company that runs Snip, e.g. `acme.in`: only its admins see System health and get its warnings. Not set: nobody |
| `RABBITMQ_MANAGEMENT_URL` | RabbitMQ's management API, for System health (default: `RABBITMQ_URL`'s host, port 15672). `RABBITMQ_URL`'s user needs the read-only `monitoring` tag |
| `HEALTH_SAMPLE_SECONDS`, `HEALTH_HISTORY_MINUTES` | The worker reads every queue every 10 s and keeps the last 60 minutes for the chart |
| `HEALTH_GROWING_MINUTES`, `HEALTH_QUIET_MINUTES` | A queue deeper at every minute mark for 5 minutes is "growing"; a warning that clears and comes back within 60 minutes isn't told again |
| `OTP_*`, `RESET_*`, `INVITE_*` | Code and link lifetimes, attempts and cooldowns |
| `APP_BASE_URL` | Public address; links in emails and the OIDC issuer |
| `SHORT_LINK_BASE_URL` | Address short links are shown with, e.g. `http://localhost:8000/dw` |
| `TRASH_DAYS` | Days a deleted link stays in Trash before it's erased (30) |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Sign in with Google |

`.env`, `keys/`, `backups/` and `report_files/` are git-ignored.

## Project layout

```text
main.py, config.py     app setup and settings
worker.py              background jobs (heartbeat, the outbox relay, the Kafka click writer, the Monday reports,
                       the System health sampler, clean-up of ended sessions, codes, old processed_events, sent
                       outbox rows, old reports and the Trash safety net) and six consumers (emails, Trash erase, delayed reminders,
                       notifications, the audit log, reports); declares both brokers on start
routes/                API endpoints, one subfolder per area (validators.py, input rules several use, stays on top)
  auth/                sign in, sign up, forgotten password, Google, Login with Snip (oauth, token, oidc documents)
  org/                 companies, invites, users, workspaces, role checks (rbac), Snip Cloud
  links/               short links, stats and CSV, sharing, QR codes and the redirect test, and, registered
                       last, the public redirect /{code}
  notify/              the admin's email log, notifications
  admin/               the audit log, reports, System health
services/              the logic, in the same subfolders (on top: rate_limit.py, idempotency.py for
                       Idempotency-Key, cleanup.py for the worker's clean-up)
  auth/                sessions, codes, passwords, magic links and the pages they open, Google OIDC, signing
                       keys, OAuth
  org/                 user helpers, Snip Cloud projects, free email providers
  links/               short-link rules, the redirect's lookup and cache, clicks (sent to Kafka, buffered,
                       saved by the click writer), stats and CSV, limit alerts, QR codes, the destination check
  notify/              mail (mailer.py), the email worker (email_worker.py), notifications and choices
  admin/               the audit log, reports and their PDF (reports.py, report_pdf.py), System health
  messaging/           Module 4's plumbing: the event envelope (events.py), RabbitMQ topology, publishing and
                       consumers (rabbit.py), Kafka topics (kafka.py), start-up and health for both
                       (brokers.py), the outbox and its relay (outbox.py), exactly-once work
                       (processed_events.py), delayed jobs: Trash erase and reminders (delayed.py)
database/              Postgres engine, models, tenant context for RLS, app-role setup, Redis client
middleware/            auth (hashing, session check, roles), errors, logging
alembic/versions/      migrations 0001–0021
templates/             email pages, link pages, and the short-link pages (404, 410, 429, preview)
tests/                 pytest suite (throwaway database per run), in the same subfolders, plus lab/ for the
                       Module 4 lab's tools; conftest.py, helpers.py and the rate-limit and idempotency tests on top
e2e/                   Playwright tests of the main flows, run against docker compose
loadtest/              the Module 2 load test: load generator, Postgres monitor, runs, report.html
docker/                container start-up: secrets, entrypoint, the snip_app password
Dockerfile, docker-compose.yml   the API image (also used by the worker) and the whole stack
frontend/              Snip web app (Next.js, own Dockerfile)
xyz/                   example app using Login with Snip
```

## Tests

```bash
.venv/bin/pytest          # backend: temporary Postgres database, Redis database 15, RabbitMQ vhost snip_test,
                          # Kafka topics snip-test-* (RabbitMQ and Kafka must be running)
cd xyz && npm test        # XYZ: ID token and signed-cookie checks
```

The suites focus on attacks: wrong redirect URIs, PKCE mismatch, reused or expired codes, other companies' data,
forged tokens and cookies. The app's side of the backend tests logs in as a throwaway member of `snip_app`, so
every request runs under the same row-level security as in real life; `tests/org/test_row_level_security.py` also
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

### Module 4 lab (failure drills)

```bash
.venv/bin/python loadtest/lab.py up            # the lab's own Kafka (:19092), Mailpit (:11025, web :18025), two switches
.venv/bin/python loadtest/lab.py db --fresh    # the throwaway database snip_load
.venv/bin/python loadtest/env.py MODE=redis SWITCHED=1 .venv/bin/python loadtest/drills.py postgres
#   then the same with rabbitmq, kafka, overflow, kill, otp and mail (the mail drill takes about 19 minutes)
.venv/bin/python loadtest/report4.py           # → loadtest/module4.html
.venv/bin/python loadtest/lab.py down
```

Each drill starts its own API (4 processes) and worker on port 8001, breaks one thing while traffic comes in, and
checks what the PRD expects (section 19): every redirect still answered with a 302, no event lost or saved twice,
emails retried and then sent exactly once. The app reaches Postgres and RabbitMQ through switches that drop every
connection, as stopping a container does. The Postgres switch can also hold each reply 250 ms, so the kill -9
drill can kill the worker after a batch is saved and before Kafka is told. Kafka and Mailpit are the lab's own
copies, stopped and started for real.
Homebrew's services are never touched. Keep the laptop awake (lid open, on power): a drill stops by itself if the
computer sleeps, because timings taken across a sleep mean nothing. The tests share the `snip_test` vhost, so don't
run them while a drill runs.
