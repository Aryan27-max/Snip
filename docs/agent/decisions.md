# Decisions

_Checked against commit `121692a` on 2026-12-24._

Why Snip is built the way it is. Each decision says why, what it costs, and where it lives. Before you change
one, read its cost, ask the owner, and update this page in the same change. Where Snip goes beyond or against the
PRD, the requirement ID is named; [`overview.md`](overview.md) lists the differences in short.

## Where Snip differs from the PRD

### Next.js, not React and Vite

- **Why:** the web app existed before Module 2 (it came with the sign-in service), and its `/api` rewrite makes
  the API the same origin as the pages. So the session cookie can be `SameSite=Lax` and `HttpOnly` with no CORS
  set-up, and the Login with Snip pages get headers that forbid framing. The owner decided to keep it.
- **Cost:** a Node server in production (the `web` container), and Next.js's own rules
  ([`frontend.md`](frontend.md)).

### Postgres 18, not 16

- **Why:** it's what Homebrew installs and what the Docker image uses (`postgres:18-alpine`). Only 18 is tested.

### Kafka for clicks; RabbitMQ for the rest (Module 4)

- **Why** (decided 2026-12-23): clicks are a stream of small facts, many a second. Kafka keeps one link's clicks
  in order (the key is the link id), keeps them for 7 days after they're read, so the click writer can be replayed
  from any point (AC16), and lets a new reader start later. RabbitMQ stays for work that needs retries, delays and
  priority: emails, notifications, the audit log, reports, delayed jobs. The PRD's `clicks.write` queue (AC14) is
  the Kafka topic `clicks` here.
- **Cost:** two brokers to run and watch. Locally Kafka is one node with no copies.
- **Where:** `services/messaging/kafka.py`, `services/links/clicks.py` ([`messaging.md`](messaging.md)).

### A sliding window for rate limits, counted in Redis (FR-RL1)

- **Why:** the PRD's fixed one-minute window let 600 requests through in 4 seconds against a 300-a-minute limit
  (a burst just before and just after the minute's end, measured in the scaling lab). The sliding window costs the
  same, one counter per minute, and remembers the burst (decided 2026-12-23: keep it). Redis is the default
  because in Postgres one busy visitor's counter rows became a queue of row locks.
- **Cost:** the count is an estimate: it assumes last minute's requests were spread evenly.
- **Where:** `services/rate_limit.py`. `RATE_LIMIT_BACKEND=postgres` uses the PRD's `rate_limits` table, and every
  rate-limit test runs on both.

### Two redirect modes (FR-R1 to FR-R7)

- **Why:** `REDIRECT_MODE=postgres` is the PRD's redirect exactly: read Postgres, save the click, answer 302. The
  default, `redis`, caches links in Redis and sends clicks to Kafka: the scaling lab measured about 2,400
  redirects a second with Postgres alone and 6,250 with Redis, and the click write left the request.
- **Cost:** two code paths, so the redirect tests that depend on the mode run in both. An edited link can be served from
  the cache for up to 300 s if Redis missed the change ([`redis.md`](redis.md)).

### Other names for the same things

- **Why:** paths and tables like `/auth/activate`, `magic_links`, `login_otps`, `companies.domain` and
  `users.is_active` come from the sign-in service, before the PRD. Renaming them would change the API and need
  migrations for no change in behaviour.
- **Where:** [`api.md`](api.md), [`database.md`](database.md).

### Admins always need a second step (FR-A2)

- **Why:** the PRD lets an admin turn on a second step. Snip always asks admins for their password and an emailed
  code (or Google and a code), because an admin account can disable people, reset passwords and read the audit
  log. A code alone never signs an admin in.
- **Where:** `routes/auth/auth.py`, `routes/auth/google_auth.py` ([`security.md`](security.md)).

### A click-limit alert, not a spike alert

- **Why:** Snip keeps no "normal rate" per link to compare with. The alert fires when a link reaches its
  5,000-a-minute redirect limit, at most once an hour.

### Additions

- **Login with Snip and Snip Cloud:** where the project began. Apps sign people in with Snip (OpenID Connect).
- **Sign in with Google:** a non-goal in the PRD, kept from the sign-in service. It only matches people who
  already have an account; admins still need a code after it.
- **System health:** every company's queues, lag and errors in one page, so only the admins of the company that
  runs Snip (`OPS_COMPANY_DOMAIN`) see it. Empty means nobody does.

## How it's built

### Postgres is the source of truth

Redis holds only what can be lost or rebuilt: the link cache, the rate-limit counters, the worker's heartbeat and System
health's samples. Kafka carries clicks to Postgres, and keeps them 7 days for replays. Emails, events and reports all
start from a row in Postgres or a message that is retried.

### Row-level security as the last check

- **Why:** a person's access is checked three times: by the route (the role), by the service (the workspace, the
  owner) and by a Postgres policy on every table with company data. A bug in the first two still can't show one
  company's rows to another (AC5, AC6).
- **Cost:** every query runs inside a context (`database/tenant.py`); lookups before the company is known (sign-in,
  the redirect) go through the `SECURITY DEFINER` function `snip_find()`.
- **Rule:** the app connects as `snip_app` (`NOBYPASSRLS`). Never bypass it ([`database.md`](database.md)).

### Sessions on the server, not tokens

- **Why:** a session is a row, so signing out, "sign out everywhere", a password change or disabling someone ends
  it at once; a disabled person's next request gets 401 (AC4). A signed token would stay valid until it expired.
- **Cost:** one indexed lookup per request.

### Only hashes of secrets

| Secret | Kept as | Why that hash |
|---|---|---|
| Session, invite and reset links, client secrets | SHA-256 | random and long: a fast hash is enough |
| 6-digit codes | HMAC with `JWT_SECRET` | a million values: a plain hash would be tried in seconds |
| Passwords | SHA-256, then bcrypt | slow on purpose; SHA-256 first because bcrypt reads only 72 bytes |
| Click IPs | HMAC with `JWT_SECRET`, 32 hex | IPv4 has only 4 billion values: a plain hash could be reversed |

Codes and one-time links in email messages are sealed (Fernet, key derived from `JWT_SECRET`), so they're never
readable in RabbitMQ or `email_log`.

### Same answer whether an account exists or not

Sign-in, code requests and "forgot password" answer the same for a known and an unknown email, take as long
(bcrypt runs against a decoy hash), and count toward the same limits. A stranger learns nothing.

### Limits fail open on redirects, closed on sign-in

When the counter store doesn't answer in time, a redirect goes through (a short link must keep working; skipped
checks are counted on `/health`), but sign-in, codes and resets answer 503: sign-in is never unguarded.

### The outbox

- **Why:** "change, commit, then publish" loses the event if the API dies in between; "publish, then commit" sends
  events for changes that never happened. So a change and its event are saved in one transaction, and the
  worker's relay publishes the row later (FR-MQ6).
- **Cost:** events leave up to `OUTBOX_RELAY_SECONDS` late. Emails don't use it: they go straight to RabbitMQ so a
  sign-in code never waits; if RabbitMQ doesn't take one, the request sends it directly.

### Done once: at-least-once delivery, exactly-once effect

Every message can come twice (a relay that died before marking a row, a consumer that died before its ack). Each
consumer records `(consumer, event_id)` in `processed_events` in the same transaction as its work; clicks use the
unique `clicks.event_id` instead. Event ids are ULIDs: unique, and they sort by time (AC16, AC19).

### Clicks: buffer, batch, commit after

The API sends each click to Kafka; when Kafka is down or slow it keeps them in memory (`CLICK_BUFFER_SIZE`, 20,000
per process) and sends them later; past that, a click is counted and logged as lost (FR-MQ4). The click writer
saves a batch, then commits the Kafka offset, so a crash repeats a batch and never skips one (AC15).
**Cost:** what's in the buffer is lost if the process crashes ([`known-limits.md`](known-limits.md)).

### Delayed jobs are waiting messages, not cron

A job is a message sent when something happens (a link goes to Trash, a link is shared until a date, an invite is sent),
held by RabbitMQ until its time. Nothing is cancelled: each message carries what was true when it was sent, and the
worker checks that it still is. The clean-up job is the backstop for Trash (AC22).

### Queues and topics declared in code

RabbitMQ's exchanges and queues and Kafka's topics are declared at start-up, idempotently. Kafka's automatic topic
creation is off, so a typo in a topic name fails loudly.

### One worker program

All background work runs in `python -m worker`. Several copies can run: reports are claimed with `SKIP LOCKED`,
System health's sampling with a Redis lock, and the queues share their messages ([`worker.md`](worker.md)).

### The signing key is a file

`keys/snip_signing_key.pem`, made on first use, never in the database. Its `kid` is the key's thumbprint, and
deleting the file rotates it.

### Migrations are never squashed

The owner decided to keep all 21, so the database shows how the project grew ([`history.md`](history.md)). Add a
new one; never edit or delete one ([`migrations.md`](migrations.md)).
