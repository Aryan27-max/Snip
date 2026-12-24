# Snip

A link shortener for companies: short links with QR codes and click analytics, team sign-in with roles, and
"Login with Snip" for other apps.

A company signs up with its work email domain and invites its team. People make short links in workspaces,
share them and see who clicked. Clicks stream through Kafka and background work (emails, notifications,
reports) runs through RabbitMQ, so a visitor's redirect never waits on any of it.

## What it does

- **Companies and roles**: one company per email domain, with four roles: Admin, Coordinator, Member and Viewer.
- **Sign-in**: password, emailed code or Google. Admins always need a password and a code.
- **Short links**: kept in workspaces, with custom aliases, QR codes, a change history and a 30-day Trash.
- **Redirects**: `GET /<code>` answers with a 302 at once and counts the click.
- **Analytics**: clicks over time, sources, devices and countries. Share one link with a Viewer. PDF and CSV reports.
- **Background work**: emails with retries, in-app notifications, an audit log and reminders.
- **Login with Snip**: Snip is an OpenID Connect provider. `xyz/` is an example app that uses it.
- **Admin pages**: Users, Email log, Audit log, and System health for the people who run Snip.

# Technologies 
<div align="center">

<img src="https://skillicons.dev/icons?i=python,typescript,docker,kafka,rabbitmq,redis,postgres,nextjs,html" />

</div>

## Architecture

```mermaid
flowchart TB
    member["Team member<br/>in a browser"]
    xyz["Another app<br/>like XYZ"]
    visitor["Visitor<br/>opens a short link"]

    member --> web["Web app<br/>Next.js"]
    xyz -- "Login with Snip" --> web
    web --> api["API<br/>FastAPI"]
    visitor -- "GET /code" --> api

    api --> redis[("Redis<br/>cache, rate limits")]
    api -- "clicks" --> kafka[["Kafka<br/>click stream"]]
    api -- "jobs" --> rabbit[["RabbitMQ<br/>background work"]]
    api --> pg[("Postgres<br/>all the data")]
    kafka --> worker["Worker<br/>background jobs"]
    rabbit --> worker
    worker --> pg
    worker -- "emails" --> mail["Mail server"]
```

| Part | Its job |
|---|---|
| Web app (`frontend/`) | The screens people use |
| API (`main.py`) | Every request: sign-in, links, the public redirect |
| Worker (`worker.py`) | Everything that must not slow a request down: saving clicks, emails, notifications, reports, delayed jobs |
| Postgres | The source of truth. Row-level security keeps each company's data apart |
| Redis | The short-link cache and the rate-limit counters |
| Kafka | The click stream |
| RabbitMQ | Background work that needs retries, delays and priority |

## Inside the API

```mermaid
flowchart LR
    req["Request"] --> mw["middleware/<br/>who is signed in?"]
    mw --> route["routes/<br/>check the input<br/>and the permission"]
    route --> svc["services/<br/>the rules and the work"]
    svc --> db["database/<br/>the tables"]
    db --> pg[("Postgres<br/>row-level security")]
    wk["worker.py"] --> svc
```

- A request passes four layers. `routes/` and `services/` are split into the same areas: auth, org, links,
  notify and admin.
- The worker uses the same services as the API, without the HTTP layer.
- Every database transaction tells Postgres who is asking, and Postgres only shows that company's rows. A missing
  `WHERE company_id = …` still can't leak another company's data.

## How a click works

```mermaid
sequenceDiagram
    actor V as Visitor
    participant API
    participant R as Redis
    participant K as Kafka
    participant W as Worker
    participant PG as Postgres

    V->>API: GET /diwali-mix
    API->>R: rate limit, and which link is it?
    Note over API,R: on a cache miss, ask Postgres once
    API->>K: the click (waits at most 200 ms)
    API-->>V: 302 to the destination
    W->>K: read up to 200 clicks
    W->>PG: save them with one INSERT
    W->>K: done up to here (only after saving)
```

- The visitor never waits on Postgres or the worker.
- If Kafka is slow or down, clicks wait in the API's memory (up to 20,000 per process) and are sent again every
  second.
- Every click has its own id, so a click that is read twice is still saved once.

## How background work works

```mermaid
flowchart LR
    change["A change<br/>like sharing<br/>a link"] -- "saved together" --> outbox[("outbox table")]
    outbox -- "relay, every 0.5 s" --> rabbit[["RabbitMQ"]]
    email_req["An email<br/>like a<br/>sign-in code"] --> rabbit

    subgraph worker["Worker"]
        email["Email sender"]
        notes["Notifications"]
        audit["Audit log"]
        reports["Reports"]
        later["Delayed jobs"]
    end

    rabbit --> email & notes & audit & reports & later
    email --> mail["Mail server"]
```

- **The outbox**: a change and its event are saved in one transaction. A crash or a RabbitMQ outage can't lose
  the event; it goes out when RabbitMQ is back.
- **Priority**: sign-in codes and resets jump ahead of bulk mail.
- **Exactly once**: each consumer does a message's work once, even if the message arrives twice. A message that
  keeps failing is retried, then parked in a dead-letter queue with the reason.
- **Later, without cron**: erasing a link 30 days after it goes to Trash, and reminders before a share or an invite
  ends, are messages that wait in RabbitMQ.

## Data model

```mermaid
erDiagram
    COMPANY ||--o{ USER : employs
    COMPANY ||--o{ WORKSPACE : has
    USER }o--o{ WORKSPACE : "works in"
    WORKSPACE ||--o{ LINK : holds
    USER ||--o{ LINK : owns
    LINK ||--o{ CLICK : gets
    LINK ||--o{ LINK_SHARE : "shared with a Viewer"
    COMPANY ||--o{ OAUTH_CLIENT : "registers apps"
```

The main tables only. The rest hold sessions and codes, notifications, reports, the outbox, the email log and the
audit log: 29 in all. Every table with company data carries `company_id` and is filtered by row-level security.
Passwords, tokens and codes are only ever stored as hashes.

## Login with Snip

```mermaid
sequenceDiagram
    actor P as Person
    participant X as XYZ app
    participant S as Snip

    P->>X: Login with Snip
    X->>S: send the browser to Snip (with a PKCE challenge)
    P->>S: sign in and press Allow
    S-->>X: back to XYZ with a one-time code
    X->>S: swap the code for an ID token (server to server)
    S-->>X: ID token signed with Snip's key
    X-->>P: signed in
```

Standard OpenID Connect: the authorization code flow with PKCE. Companies register their apps in Snip Cloud.

## Design decisions

- **Postgres stays off the click path.** Redirects read Redis's cache (Postgres only on a cache miss) and hand
  the click to Kafka; the worker saves clicks in batches.
- **Kafka for clicks, RabbitMQ for work.** Clicks are a stream of facts: Kafka keeps them, can replay them, and
  keeps one link's clicks in order. Emails, reports and delayed jobs need retries, delays and priority, which
  RabbitMQ is built for. (The PRD puts clicks on RabbitMQ too; this is our choice.)
- **The outbox.** An event is saved with its change, so nothing is lost when RabbitMQ is down.
- **Row-level security.** Postgres itself keeps companies apart. The app connects as an ordinary database user
  that can't skip the rules.
- **Sliding-window rate limits.** No double burst at the turn of the minute, for the same cost as a fixed window.
- **Server-side sessions.** The browser holds only an httpOnly cookie, and the server stores just its hash.

## Tech stack

| Part | Built with |
|---|---|
| Web app | Next.js 16, React 19, Tailwind CSS 4, three.js |
| API and worker | Python 3.12+, FastAPI, SQLAlchemy 2 (async), Alembic, Pydantic |
| Data | Postgres 16+, Redis 7+ |
| Messaging | Kafka 4 (KRaft), RabbitMQ 4 |
| Email | SMTP (Mailpit on your machine) |
| Tests | pytest, Playwright; CI on GitHub Actions |

## Project layout

```text
main.py        starts the API
worker.py      starts the background worker
config.py      reads the settings from .env
routes/        the API's addresses, by area: auth, org, links, notify, admin
services/      the real work, in the same areas, plus messaging (Kafka, RabbitMQ, the outbox)
database/      the tables, the Postgres and Redis connections, row-level security
middleware/    runs on every request: sign-in check, permissions, errors, logs
alembic/       database migrations
templates/     emails and small HTML pages
tests/         the backend tests, in the same areas
frontend/      the Snip web app (Next.js)
xyz/           an example app that uses Login with Snip
e2e/           browser tests (Playwright)
loadtest/      load tests, failure drills and their reports
docker/        container start-up helpers
```

## Run it

### With Docker

```bash
docker compose up --build    # web http://localhost:3000 · API http://localhost:8000/docs · mail http://localhost:8025
docker compose down          # stop (the data is kept)
docker compose down -v       # stop and erase the data and the secrets
```

No `.env` is needed: the first start makes every secret itself, and no secret is in the repository.

### On your machine

You need Python 3.12+, Node 22.18+, Postgres 16+, Redis 7+, RabbitMQ 4+, Kafka 4+ and
[Mailpit](https://mailpit.axllent.org/).

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.lock   # exact versions
cp .env.example .env                       # then fill in your own values
.venv/bin/alembic upgrade head             # build the database
.venv/bin/python -m database.app_role      # once: a password for snip_app, the app's database user
.venv/bin/uvicorn main:app --reload --no-proxy-headers   # API: http://localhost:8000/docs
.venv/bin/python -m worker                 # the worker, in a second terminal
cd frontend && npm install && npm run dev  # web app: http://localhost:3000
```

<details>
<summary>Setting up Redis, RabbitMQ and Kafka</summary>

- **Redis**: needs a password and must listen on `127.0.0.1` only (`requirepass` and `bind` in `redis.conf`).
- **RabbitMQ**: its own user and two vhosts, `snip` for the app and `snip_test` for the tests. The built-in
  `guest` account isn't used.

  ```bash
  brew install rabbitmq kafka && brew services start rabbitmq && brew services start kafka
  rabbitmqctl add_vhost snip && rabbitmqctl add_vhost snip_test
  rabbitmqctl add_user snip '<a long random password>' && rabbitmqctl set_user_tags snip monitoring
  rabbitmqctl set_permissions -p snip snip '.*' '.*' '.*' && rabbitmqctl set_permissions -p snip_test snip '.*' '.*' '.*'
  ```

- **Kafka**: in `server.properties`, set
  `listeners=PLAINTEXT://127.0.0.1:9092,CONTROLLER://127.0.0.1:9093` and `auto.create.topics.enable=false`
  (Snip makes its own topics).
- Put `RABBITMQ_URL` and `KAFKA_BOOTSTRAP_SERVERS` in `.env`. `GET /health` then shows whether every piece is up.

</details>

<details>
<summary>Trying Login with Snip with the XYZ example app</summary>

1. In Snip, open Snip Cloud (`/cloud`) and make a project with the redirect address
   `http://localhost:3002/login/snip`.
2. Copy `xyz/.env.example` to `xyz/.env.local` and put the project's client ID and secret in it.
3. Run `cd xyz && npm install && npm run dev`, then open http://localhost:3002.

</details>

## Tests

```bash
.venv/bin/pytest           # backend (needs Postgres, Redis, RabbitMQ and Kafka running)
cd xyz && npm test         # the example app's token and cookie checks
```

Browser tests run against the Docker stack:

```bash
INVITE_RESEND_SECONDS=1 docker compose up --build -d
cd e2e && npm install && npx playwright install chromium && npx playwright test
```

The backend tests focus on attacks: other companies' data, forged tokens and cookies, reused or expired codes,
wrong redirect addresses.

GitHub runs the backend tests, and the web app's lint and build, on every push to `main` and every pull request
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

## Proven under load

- **1,000 users for 5 minutes** on one laptop: 6,530 requests a second, p95 of 221 ms, and 0 of 1,945,601 clicks
  lost. With Postgres on every click, as in Module 2, the p95 was 761 ms.
- **All 7 failure drills pass**: Postgres, RabbitMQ or Kafka down for 60 s, a full click buffer, the click writer
  killed mid-batch, a sign-in code during a 500-email blast, and the mail server down for 12 minutes.
- **Reports**: `loadtest/report.html` (Modules 2 and 3) and `loadtest/module4.html` (Module 4).

## Documentation

- **For people**: [`docs/human/`](docs/human/README.md): how to start, how it works, every feature, the API, the
  database, how it grew, troubleshooting and a glossary.
- **For AI coding agents**: [`AGENTS.md`](AGENTS.md), then [`docs/agent/`](docs/agent/README.md): every detail,
  how the project grew, and the guardrails.

# **Made with ❤️ by [Aryan Gupta](https://github.com/Aryan27-max)**