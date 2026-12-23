# Architecture: how the parts fit and how work travels

_Checked against commit `121692a` on 2026-12-23._

Snip is one API, one background worker and one web app, around four data services. This page explains each part,
then follows a signed-in request, a click and a background job from start to end, and says what happens when a
part is down. Tables, queues, keys and settings each have a page of their own: [`database.md`](database.md),
[`messaging.md`](messaging.md), [`redis.md`](redis.md) and [`config.md`](config.md).

## The big picture

```mermaid
flowchart TB
    people["A company's people<br/>in a browser"]
    xyz["XYZ, an outside app<br/>using Login with Snip"]
    visitor["Anyone opening<br/>a short link"]
    web["Web app<br/>Next.js :3000"]
    api["API<br/>FastAPI :8000"]
    worker["Worker<br/>python -m worker"]
    pg[("Postgres")]
    redis[("Redis")]
    kafka[["Kafka<br/>topic clicks"]]
    rabbit[["RabbitMQ"]]
    mail["Mail server<br/>Mailpit in development"]

    people --> web
    xyz --> web
    web -->|"/api/* forwarded"| api
    visitor -->|"GET /code"| api
    api --> pg
    api --> redis
    api -->|clicks| kafka
    api -->|emails| rabbit
    kafka -->|clicks| worker
    rabbit <-->|"sends events,<br/>takes work"| worker
    worker --> pg
    worker --> redis
    worker --> mail
```

## The processes

| Process | Start it with | Port | What it does |
|---|---|---|---|
| API | `.venv/bin/uvicorn main:app --reload --no-proxy-headers` | 8000 | The JSON API the web app calls, the public redirect `/<code>`, `/health`, and the OpenAPI docs at `/docs` |
| Worker | `.venv/bin/python -m worker` | none | Saves clicks from Kafka, sends the outbox to RabbitMQ, runs the RabbitMQ consumers and the timed jobs |
| Web app | `cd frontend && npm run dev` | 3000 | Every page people use. It forwards `/api/*` to the API |
| XYZ | `cd xyz && npm run dev` | 3002 | An example outside app that signs people in with Login with Snip |
| Postgres 18 | a brew service, or the `postgres` container | 5432 | Everything that must last. The source of truth |
| Redis | a brew service, or the `redis` container | 6379 | The link cache, rate-limit counters, the worker's heartbeat, System health samples |
| Kafka 4.4 (KRaft) | a brew service, or the `kafka` container | 9092 | The `clicks` topic |
| RabbitMQ 4.4 | a brew service, or the `rabbitmq` container | 5672, 15672 | Background work (vhost `snip`). Port 15672 is its management API, which System health reads |
| Mail server | Mailpit in development | 1025 (SMTP), 8025 (web) | Receives every email Snip sends |

Several API processes and several workers can run at once: they share everything through Postgres, Redis and the
brokers. An API process keeps little to itself: its click buffer and the counts `/health` shows. Workers split the
click topic's 3 partitions between them (consumer group `click-writer`), share every RabbitMQ queue, and take turns
sampling System health (one at a time, by a lock in Redis).

`docker compose up --build` runs the whole stack in containers; `docker-compose.yml` lists them. Every published
port is bound to 127.0.0.1.

## How the browser reaches the API

- The browser only ever talks to the web app. `frontend/next.config.ts` forwards `/api/:path*` to
  `API_URL` (default `http://127.0.0.1:8000`): `/api/auth/login` becomes `/auth/login` on the API. The browser
  sees one origin, so the session cookie just works and the API needs no CORS setup.
- `frontend/src/lib/api.ts` makes every call. It adds the `X-CSRF-Token` header and turns error answers into
  messages.
- **Short links skip the web app.** They live at `SHORT_LINK_BASE_URL` (default `http://localhost:8000`), the
  API itself: `http://localhost:8000/diwali-mix`.
- `APP_BASE_URL` is the web app's public address. Emailed links point there, and the Login with Snip issuer is
  `APP_BASE_URL` + `/api`.
- The API believes `X-Forwarded-For` (the visitor's address, used by rate limits and click hashes) only from the
  addresses in `TRUSTED_PROXIES`: by default 127.0.0.1 and ::1, the Next.js server.
- The Login with Snip pages (`/oauth/*`) can't be shown inside another site's frame (`X-Frame-Options: DENY`),
  so a hidden frame can't trick anyone into pressing "Allow".

## Inside the API: four layers

```mermaid
flowchart LR
    req["A request"] --> mw["middleware/<br/>who is signed in,<br/>permissions, errors"]
    mw --> route["routes/area/<br/>input and permission"]
    route --> svc["services/area/<br/>the rules and queries"]
    svc --> db["database/<br/>tables, connections,<br/>company context"]
    db --> pg[("Postgres<br/>row-level security")]
    worker["worker.py"] --> svc
```

| Layer | Its job |
|---|---|
| `middleware/` | `auth.py`: the session cookie, the CSRF check, the per-person rate limit. `permissions.py`: the role matrix and `require(Action.X)`. `errors.py`: one error shape for everything. `logs.py`: how log lines look. `main.py` adds `log_requests` around every request |
| `routes/<area>/` | One `APIRouter` per file. Reads and validates the input (Pydantic models, `routes/validators.py`), checks the permission, runs the request's steps and owns its transaction: it commits. A query that only one route needs may stay in its file |
| `services/<area>/` | The rules and queries that several routes or the worker need: codes and destinations, sessions, clicks, emails, the outbox, reports. The worker calls these same functions |
| `database/` | `models.py` (every table as a class), `db.py` (the connection pool), `tenant.py` (tells Postgres who is asking), `redis.py` |

**The order of the routers matters.** `main.py` adds `link_qr`, `link_sharing` and `link_stats` before `links`,
so `/links/shared`, `/links/alerts` and `/links/export.csv` match before `/links/{link_id}`. It adds the redirect
router **last**: `/{code}` matches any one path segment, so it would hide every route after it. The words the API
uses (`health`, `links`, `auth` …) are reserved, so no short link can take them (`services/links/links.py`).

## A signed-in request, step by step

Take `GET /api/links` from the Links page.

1. `api.ts` calls `/api/links` with the browser's cookies. Next.js forwards it to `http://127.0.0.1:8000/links`.
2. `log_requests` (`main.py`) starts its timer.
3. FastAPI runs the route's dependencies. `get_db` (`database/db.py`) gives the request its own database session.
   The pool holds 20 connections and no more (`DB_POOL_SIZE`), so request 21 waits for a free one.
4. `get_current_user` (`middleware/auth.py`):
   - no `snip_session` cookie → 401 `SESSION_MISSING`;
   - `find_session` hashes the cookie's secret (SHA-256) and asks `person_by(db, "session", hash)`. That calls the
     database function `snip_find()`, which may look across companies, but returns only two numbers: the company
     and the person. From then on the transaction acts as that person (`use_person` sets `snip.company_id`,
     `snip.user_id` and `snip.role`);
   - an unknown or ended session, or a deactivated person → 401 `SESSION_ENDED` (an ended row is deleted);
   - a POST, PUT, PATCH or DELETE without the right `X-CSRF-Token` → 403 `CSRF_FAILED`. The right value is an HMAC
     of the session's secret, so it works only with the session it was made for;
   - over 120 requests a minute → 429 (if the counter store can't answer, the request goes ahead).
5. `require(Action.SEE_LINKS)` (`middleware/permissions.py`): a role without that action → 403 `FORBIDDEN_ROLE`.
6. The route calls services. Checks about one particular row (is this the Member's own link?) happen there.
7. Every query runs under row-level security. The policies compare each row's `company_id` (and, for personal rows,
   the person) with the settings from step 4. The settings live only until the transaction ends, so a pooled
   connection never carries them to the next request; the `after_begin` hook in `database/tenant.py` puts them
   back at the start of each new transaction. With nothing set, every table looks empty.
8. A change and the events it causes are committed together (the outbox, below).
9. On the way out, `log_requests` logs one line (`GET /links → 200 (12 ms)`, without the query string, where
   tokens can live), adds `Cache-Control: no-store` unless the route set its own, and adds `RateLimit-Limit` and
   `RateLimit-Remaining` when a limit was checked.

**Before anyone is signed in** (sign-up, sign-in, invites, password resets), the company isn't known yet.
`snip_find(kind, secret)` finds it from something only the right person holds: their email, session hash, emailed
link hash, Google id, or an app's client id. **The role `system`** is the app acting inside one company for nobody
in particular: sign-up (the company has no active admin yet), the clean-up job, and an app redeeming a code at
`/oauth/token`.

**Errors** all have one shape: `{"status_code": 404, "error": "USER_NOT_FOUND", "message": "…"}`. A route raises
`AppError(status, CODE, message)` for what it expects; anything else goes through `unexpected()`, which logs the
traceback, rolls back, and answers 503 `DB_NOT_ACTIVE` when Postgres can't be reached, or 500 `INTERNAL_ERROR`.

## The public redirect

`GET /<code>` has no sign-in and no Snip page: just a 302 (`routes/links/redirects.py`,
`services/links/redirects.py`).

```mermaid
sequenceDiagram
    participant V as Visitor
    participant A as API
    participant R as Redis
    participant P as Postgres
    participant K as Kafka
    participant W as Worker
    V->>A: GET /diwali-mix
    A->>R: rate limits for the IP and the code, in one pipeline
    A->>R: GET link:diwali-mix
    opt not cached
        A->>P: snip_link_by_code()
        A->>R: keep the answer 5 minutes, unless the link changed meanwhile
    end
    A->>K: click.recorded, acks=all, wait at most 200 ms
    Note over A,K: Kafka slow or down: the click waits in this API process's buffer
    A-->>V: 302 to the destination
    K->>W: a batch of up to 200 clicks
    W->>P: INSERT, skipping event_ids already saved, then COMMIT
    W->>K: commit the offset
```

1. **Rate limits.** The visitor's IP may make 300 requests a minute (IPv6: per /64), and one code 5,000 a minute
   from everyone, both counted in one call. Over a limit → a 429 page with `Retry-After`. The first time a code goes
   over in a minute, its workspace coordinators get an alert. If the counter store fails, the click goes ahead.
2. **Find the link.** A path that can't be a code (the shape from migration 0013) gets the 404 page at once. Codes
   match in any case: `/Diwali-Mix` opens `diwali-mix`. With `REDIRECT_MODE=redis` (the default) the answer is
   cached in Redis: `link:<code>` for 5 minutes, or 1 minute for a code that doesn't exist. Every change to a link
   adds 1 to `link-gen:<code>` and deletes the cached answer, after its commit. A lookup that missed saves its answer
   only if `link-gen` didn't move meanwhile (a small Lua script), so an edit is seen by the very next request
   (AC8). If Redis is slower than 100 ms, the lookup asks Postgres instead.
3. **Answer.** Unknown → 404 page; in Trash → 410 page; Postgres down and not cached → 503 page. `/<code>+`
   (a plus at the end) shows the preview page instead: where the link goes and which company made it.
4. **Record the click** (GET only: a HEAD is never counted). Link-preview bots (WhatsApp, Slack …) are saved with
   `is_bot` and never counted.
5. **302 Found** with `Cache-Control: private, max-age=90`. Never 301: browsers keep a 301 forever, so later clicks
   would never reach Snip and the destination could never change.

## Clicks: from the redirect to Postgres

A click row holds when, which link, where the visitor came from (`instagram`, a bare host, or `direct`), the
device, the country (from a header your proxy adds, `COUNTRY_HEADER`), `ip_hash` (an HMAC of the IP with the
server's secret: never the IP itself) and `is_bot` (`services/links/clicks.py`).

- **In the API.** The redirect gives each click an `event_id` (a ULID) and sends it to the Kafka topic `clicks`,
  keyed by link id, so one link's clicks stay in order. The producer uses `acks=all` and idempotence: Kafka confirms
  only once the click is stored, and a resend can't store it twice. The redirect waits for that confirmation, at
  most 200 ms (`KAFKA_SEND_TIMEOUT_MS`), and never waits for Postgres.
- **When Kafka is slow or down.** Kafka counts as down after an error, or after 3 slow sends in a row. The click then
  goes into this API process's buffer (20,000 clicks, about 28 MB), which is sent again every second. While Kafka is
  down, redirects skip it and go straight to the buffer; the first resend that gets through lets them back. A full
  buffer drops the click, logs it and counts it in `/health` as `clicks_lost`. The visitor gets the 302 either way.
- **In the worker.** The click writer (`ClickWriter`) reads up to 200 clicks at a time, saves them with one INSERT
  per company (`ON CONFLICT (event_id) DO NOTHING`), commits, and only then tells Kafka how far it got. A click read
  twice (a crash between the commit and the offset, a resend that got through twice) is saved once: exactly one row
  per click (AC9, AC15, AC16).
- **With `REDIRECT_MODE=postgres`** (the PRD's Module 2, kept for the load test) the redirect INSERTs the click
  itself before the 302, and the topic stays empty.

## Background work: the outbox and RabbitMQ

```mermaid
flowchart LR
    change["A request's transaction:<br/>the change and its event"] --> outbox[("outbox table")]
    outbox --> relay["worker: relay<br/>every 0.5 s"]
    relay --> events{{"snip.events"}}
    events --> inapp["notify.inapp"]
    events --> audit["audit.write"]
    events --> build["reports.build"]
    asks["A request that sends an email:<br/>a code, an invite"] --> email["email.send<br/>by priority"]
    email --> smtp["the emails consumer<br/>sends over SMTP"]
```

- **One message shape** (`services/messaging/events.py`): `event_id` (a ULID), `type` (`link.shared`),
  `company_id`, `occurred_at` and `payload`.
- **The outbox** (`services/messaging/outbox.py`). A request never publishes an event itself. It adds a row to
  `outbox` inside its own transaction, so the change and its event are committed together, or neither is. The
  worker's relay publishes waiting rows to RabbitMQ every 0.5 s, with publisher confirms, then marks them sent. If
  RabbitMQ is down, the rows wait. If the relay dies between publishing and marking, the row is published again
  with the same `event_id`, and the consumers still do the work once.
- **Three exchanges** (`services/messaging/rabbit.py`, declared in code at start-up, never by hand):
  `snip.events` (topic, routing key = the event type), `snip.delay` (messages that must wait) and `snip.dlx`
  (dead letters).
- **Who listens** is decided by queues and their bindings, never by the publisher: `notify.inapp` (notices and
  emails people asked for), `audit.write` (every event, one `audit_log` row each), `reports.build` (one report at a
  time). A new listener is a new queue and binding.
- **Emails** don't go through the outbox. Whoever sends one (the API for a code or an invite, the notifications
  consumer for a notice) publishes it straight to the `email.send` queue (`services/notify/mailer.py`) with a
  priority: sign-in codes and resets 9; invites, welcomes and notices 5; digests and report emails 1. So a code
  never waits behind bulk mail. The worker takes one at a time (`EMAIL_PREFETCH=1`), sends it over SMTP and
  logs every attempt in `email_log`. A code or link in an email travels encrypted (Fernet, with a key derived from
  `JWT_SECRET`), so it can't be read in RabbitMQ or in the log. If RabbitMQ is down, the API sends the email itself,
  over SMTP (503 if that fails too), and skips RabbitMQ for 30 seconds.
- **Retries.** A failed message is copied to a retry queue that has a time-to-live and no consumer (for example
  `email.send.retry.10s`); when the time is up, RabbitMQ hands it back. After the last retry it goes through
  `snip.dlx` to `<queue>.dlq`, with an `x-failure-reason` header.
- **Waiting without cron.** Moving a link to Trash sends a message that waits 30 days in `trash.erase.wait`, then
  reaches `trash.erase`, which erases the link unless it was restored. Reminders (a share or an invite about to end)
  hop down a ladder of fixed waits, `later.wait.1d` down to `later.wait.1s`, until they are due. RabbitMQ only
  expires the message at the front of a queue, which is why each queue holds one wait.
- **Exactly once.** Brokers deliver a message at least once. Each consumer records the `event_id`s it has handled in
  `processed_events`, in the same transaction as the work, and skips a second copy.

## The worker

`worker.py` runs six timed jobs and six consumers side by side, until Ctrl+C or SIGTERM. A job that fails is logged
and tried again after at least 5 seconds; a consumer that stops is started again after 5 seconds. One broken job
never stops the others.

| Timed job | How often | What it does |
|---|---|---|
| heartbeat | every 5 s | Writes `worker:heartbeat` to Redis, with a short expiry. `/health` reads it |
| outbox relay | every 0.5 s | Sends the waiting outbox rows to RabbitMQ (`services/messaging/outbox.py`) |
| save clicks | back to back | The click writer: one batch per run; each read waits up to a second (`services/links/clicks.py`) |
| cleanup | every 5 min | Deletes ended sessions, expired codes, old rate-limit rows, old `processed_events` and sent outbox rows, report files after 7 days (rows after 30), and Trash links whose erase message never came (`services/cleanup.py`) |
| weekly reports | every 60 s | Makes the scheduled reports that are due (`services/admin/reports.py`) |
| system health | every 10 s | Samples every queue and the click lag, keeps an hour in Redis, warns the operator's admins (`services/admin/system_health.py`) |

| Consumer | Takes from | What it does |
|---|---|---|
| emails | `email.send` | Renders and sends over SMTP; retries at +10 s, +1 min, +10 min, then `email.send.dlq` (`services/notify/email_worker.py`) |
| trash erase | `trash.erase` | Erases a link whose 30 days in Trash are over, unless it was restored (`services/messaging/delayed.py`) |
| delayed jobs | `later.due` | Moves a reminder to its next wait, or sends it on as `share.expiring` or `invite.expiring` when due |
| notifications | `notify.inapp` | Works out who should hear about an event, and how: in-app and/or email (`services/notify/notifications.py`) |
| audit | `audit.write` | One `audit_log` row per event (`services/admin/audit.py`) |
| reports | `reports.build` | Builds the PDF or CSV as the person who asked; retries at +30 s, +2 min, +10 min, then failed (`services/admin/reports.py`) |

## Where data lives

| Store | What it holds | If it's lost |
|---|---|---|
| Postgres (the database `DATABASE_URL` names) | Everything that must last: companies, people, sessions, codes, links, clicks, shares, the outbox, notifications, the email and audit logs, reports, `processed_events`, `idempotency_keys`, and `rate_limits` (only with the Postgres backend) | Real data. Back it up before any risky change |
| Redis (database 0) | Rate-limit counters `rl:<key>:<block>`, the link cache `link:<code>` and `link-gen:<code>`, `worker:heartbeat`, System health samples `snip:health:*` | Nothing that matters: it all fills again |
| Kafka | The `clicks` topic: 3 partitions, kept 7 days, so the click writer can be replayed | Clicks not yet saved |
| RabbitMQ (vhost `snip`) | Work waiting to be done. Durable queues, persistent messages | Emails, notices and jobs not yet done |
| Files | `report_files/` (built reports, `REPORTS_DIR`), `keys/snip_signing_key.pem` (signs Login with Snip ID tokens: secret) | Reports can be asked for again; a new key signs people out of outside apps |

## Two switches

| Setting | `redis` (the default) | `postgres` |
|---|---|---|
| `REDIRECT_MODE` | Links are cached in Redis; clicks go to Kafka and the worker saves them | The PRD's Module 2: every click reads Postgres and INSERTs its click before the 302 |
| `RATE_LIMIT_BACKEND` | `INCR` and `GET` in one Redis pipeline | One UPSERT per check in the `rate_limits` table |

Set both to `postgres` to measure the Module 2 design, as the load test did. Leave both at `redis` otherwise.

## When something is down

| Down | What happens | Where it shows |
|---|---|---|
| Postgres | Requests that need it answer 503 `DB_NOT_ACTIVE`. A short link still cached in Redis keeps redirecting, and its click waits in Kafka; one that isn't cached gets the 503 page | `/health` answers 503 |
| Redis | The redirect looks links up in Postgres. Sign-in, code requests and forgot password are refused with 503 (they must not go unguarded); redirects and signed-in requests go ahead unchecked, and each is counted | `/health` answers 503 `REDIS_NOT_ACTIVE`; `limit_checks_skipped` and `limit_checks_refused` |
| Kafka | Clicks wait in each API process's buffer and are resent every second; redirects stay fast. A full buffer counts its clicks as lost | `/health`: `kafka`, `click_buffer`, `clicks_lost` |
| RabbitMQ | Events wait in the outbox. Emails go out directly from the API. The worker's consumers start again when it's back | `/health`: `rabbitmq`, `outbox_waiting` |
| The worker | Nothing is lost: clicks wait in Kafka, events in the outbox, work in RabbitMQ. It all runs when the worker is back | `/health`: `worker`, `click_queue`, `outbox_waiting` |
| The mail server | Retries at +10 s, +1 min, +10 min, then `email.send.dlq`. A 5xx answer goes straight to the dead-letter queue. An admin can press Retry on the Email log | The Email log page; System health |

All of these were tested on purpose in the failure drills ([`load-lab.md`](load-lab.md)).

## Start-up and shutdown

- **The API** (`lifespan` in `main.py`) declares the RabbitMQ exchanges and queues and creates the Kafka topic
  (`brokers.prepare()`: a broker that's down is logged and doesn't stop the start), connects the Kafka producer so
  the first visitor doesn't wait for it, and starts the buffer's every-second resend. On shutdown it stops the
  resend, tries the buffer one last time, closes Kafka (which sends what it still holds), then Redis and RabbitMQ.
- **The worker** declares the same topology, starts every job and consumer, and on Ctrl+C or SIGTERM stops them;
  the click writer leaves its Kafka group, so another worker takes over its partitions at once.

## `/health`

`curl -s http://127.0.0.1:8000/health` answers 503 if Postgres or Redis can't be reached. Otherwise:

| Field | Means |
|---|---|
| `status`, `database`, `redis` | `ok`, `active`, `active` |
| `worker` | `running` if the heartbeat key exists. Reported, not failed |
| `rabbitmq`, `kafka` | `active` or `not reachable`. Reported, not failed: the redirect keeps working without them |
| `rate_limits`, `redirects` | The two switches above |
| `row_level_security` | `on (as snip_app)`, or a loud `OFF` if the app connects as a role that bypasses it |
| `click_queue` | Clicks in Kafka the worker hasn't saved yet (null if Kafka can't be asked) |
| `click_buffer`, `clicks_lost` | Clicks this API process holds while Kafka is down, and clicks it couldn't save at all since it started |
| `outbox_waiting` | Events saved but not sent to RabbitMQ yet. A number that keeps growing means RabbitMQ or the worker is down |
| `limit_checks_skipped`, `limit_checks_refused` | Limit checks the counter store couldn't answer in time, since this process started. Should be 0 |

## Login with Snip, in short

1. XYZ sends the browser to Snip's `/oauth/authorize` page with its `client_id`, `redirect_uri`, `state`, `nonce`
   and a PKCE `code_challenge`.
2. The page asks the API (`GET /api/oauth/authorize/check`) whether the request is valid. The person signs in, with
   the same Snip session as everywhere else, and presses Allow (remembered in `oauth_consents`).
3. `POST /api/oauth/authorize` hands back a one-time code (60 seconds, used once) on the app's registered
   `redirect_uri`.
4. XYZ's server swaps the code at `POST /api/oauth/token`, with its client secret and the PKCE `code_verifier`, for
   an ID token signed with RS256 (valid 10 minutes; `iss` is `OAUTH_ISSUER`, by default `APP_BASE_URL` + `/api`).
5. XYZ reads Snip's discovery document (`/.well-known/openid-configuration` under the issuer), checks the token's
   signature with the public keys at its `jwks_uri`, then starts its own session.

[`security.md`](security.md) and [`xyz.md`](xyz.md) cover every check on both sides.
