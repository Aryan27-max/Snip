# Configuration

_Checked against commit `121692a` on 2026-12-23: every setting `config.py` reads, with its default._

All of Snip's backend settings are environment variables, read once by `config.py` when the API or the worker
starts:

- `config.py` loads `.env` (next to it) **without overriding**: a variable already in the environment wins. The
  tests and the throwaway-database check in [`migrations.md`](migrations.md) rely on that.
- `DATABASE_URL` and `JWT_SECRET` are required: without them the import fails. Every other setting has a default.
- Three are checked at start and stop it with a clear error: `REDIRECT_MODE` and `RATE_LIMIT_BACKEND` must be
  `redis` or `postgres`, and `TRASH_ERASE_SECONDS` must be between 1 second and 10 years.
- Code reads settings only through `config` (`import config`, then `config.NAME`). The exceptions are `LOG_LEVEL`,
  read by `middleware/logs.py`, and `docker/set_app_password.py`, which reads the two database addresses itself.
- A change needs the API **and** the worker restarted, and both must have the same values.

`.env` is never committed and its values are never printed (rules 2 and 3 in [`AGENTS.md`](../../AGENTS.md)). The
committed `.env.example` lists the keys with placeholder values.

## Where the values come from

| Run | Settings from |
|---|---|
| Development | `.env`, made from `.env.example`. `python -m database.app_role` rewrites `DATABASE_URL` and `MIGRATIONS_DATABASE_URL` there, after backing `.env` up to `backups/` |
| Tests | `tests/conftest.py` sets its own before importing the app: a fresh database, Redis database 15, the vhost `snip_test`, the topic prefix `snip-test-`, `BCRYPT_ROUNDS=4`, `TRASH_ERASE_SECONDS=2`, an SMTP port nothing listens on, no Google, no operator company |
| Load lab | `loadtest/env.py`: the copy database `snip_load`, Redis database 14 and the vhost `snip_test`; it refuses to run pointed anywhere else |
| Docker | `docker-compose.yml` sets the addresses; `docker/entrypoint.sh` builds `DATABASE_URL`, `MIGRATIONS_DATABASE_URL` (migrate only), `RABBITMQ_URL`, `JWT_SECRET` and `OAUTH_SIGNING_KEY_FILE` from secret files that the `setup` container (`docker/make_secrets.py`) makes on the first start |

## Every setting

"Secret" marks a value that must never be printed, logged, pasted or committed.

### Database and secrets

| Setting | Default | What it does |
|---|---|---|
| `DATABASE_URL` | required. Secret | The app's connection, as `snip_app`, under row-level security ([`database.md`](database.md)) |
| `MIGRATIONS_DATABASE_URL` | `DATABASE_URL`. Secret | The tables' owner: Alembic and backups only. The API and the worker never need it |
| `JWT_SECRET` | required. Secret | The key behind several HMACs and encryptions: see "What `JWT_SECRET` protects" below |
| `DB_POOL_SIZE` | `20` | Postgres connections per API process; request 21 waits for a free one |

### Sign-in, sessions and passwords

| Setting | Default | What it does |
|---|---|---|
| `SESSION_HOURS` | `12` | The longest a session lasts after sign-in; it can't be stretched |
| `SESSION_IDLE_MINUTES` | `30` | A session ends after this long without a request |
| `BCRYPT_ROUNDS` | `12` | The cost of password hashing (4 to 31) |
| `PWNED_PASSWORDS_CHECK` | `false` | Also ask Have I Been Pwned whether a new password leaked (only 5 characters of its SHA-1 leave the server). The built-in list is always checked |
| `OTP_MINUTES` | `10` | How long an emailed code works |
| `OTP_MAX_ATTEMPTS` | `5` | Wrong tries before a code is locked |
| `OTP_RESEND_SECONDS` | `60` | The wait before another code can be sent |
| `RESET_LINK_MINUTES` | `30` | How long an admin's reset link works |
| `RESET_RESEND_SECONDS` | `60` | The wait before another reset link can be sent |
| `INVITE_LINK_HOURS` | `48` | An invite link's default life (an admin picks 24, 48 or 168) |
| `INVITE_RESEND_SECONDS` | `60` | The wait before an invite can be resent |

### Addresses and visitors

| Setting | Default | What it does |
|---|---|---|
| `APP_BASE_URL` | `http://127.0.0.1:8000` | The web app's public address: links in emails, Google's return address, the authorize page, and whether cookies are `Secure` (https). Set it to the web app (`.env.example` has `http://localhost:3000`). The default is the API itself, whose own simple invite and reset pages then open |
| `SHORT_LINK_BASE_URL` | `http://localhost:8000` | Where short links live: `SHORT_LINK_BASE_URL/<code>`. The API answers them at its root |
| `TRUSTED_PROXIES` | `127.0.0.1,::1` | Our own proxies (the Next.js server). Only from these is `X-Forwarded-For` believed for the client IP, and the country header read |
| `COUNTRY_HEADER` | empty | A header with the visitor's 2-letter country that a proxy or CDN adds (e.g. `CF-IPCountry`). Empty: clicks have no country |

### Email

| Setting | Default | What it does |
|---|---|---|
| `SMTP_HOST`, `SMTP_PORT` | `localhost`, `1025` | The mail server. In development, a local mail catcher |
| `SMTP_USER`, `SMTP_PASSWORD` | empty. `SMTP_PASSWORD` is secret | Its login, if it needs one |
| `SMTP_STARTTLS` | `false` | Upgrade the connection to TLS |
| `SMTP_FROM` | `Snip <no-reply@snip.local>` | The sender |
| `SMTP_TIMEOUT_SECONDS` | `10` | One send gives up after this (FR-EM1) |
| `EMAIL_PREFETCH` | `1` | Emails the worker holds at once. 1 means a sign-in code queued behind 500 digests goes next |
| `RABBIT_RETRY_SECONDS` | `30` | After RabbitMQ fails, the API sends emails itself for this long |

### Redis, limits and the redirect

| Setting | Default | What it does |
|---|---|---|
| `REDIS_URL` | `redis://127.0.0.1:6379/0`. Secret when it holds a password | Rate limits, the link cache, the heartbeat, System health ([`redis.md`](redis.md)) |
| `REDIS_TIMEOUT_MS` | `100` | A cache call slower than this counts as failed; the redirect asks Postgres |
| `REDIS_MAX_CONNECTIONS` | `500` | Redis connections per process |
| `REDIS_POOL_WAIT_MS` | `100` | How long a request waits for a free one |
| `RATE_LIMIT_BACKEND` | `redis` | Where the limit counters live: `redis`, or `postgres` (the `rate_limits` table) |
| `RATE_LIMIT_TIMEOUT_MS` | `100` | A limit check slower than this counts as failed; each rule then lets the request through or refuses it, as [`redis.md`](redis.md) lists |
| `REDIRECT_MODE` | `redis` | `redis`: links cached in Redis, clicks through Kafka. `postgres`: every redirect reads Postgres and saves its click there (the PRD's Module 2, kept for load tests) |

### Brokers, clicks and background work

| Setting | Default | What it does |
|---|---|---|
| `RABBITMQ_URL` | `amqp://127.0.0.1:5672/snip`. Secret | RabbitMQ, its user and vhost ([`messaging.md`](messaging.md)) |
| `RABBITMQ_MANAGEMENT_URL` | empty: `RABBITMQ_URL`'s host, port 15672 | RabbitMQ's management API, for System health |
| `KAFKA_BOOTSTRAP_SERVERS` | `127.0.0.1:9092` | Kafka |
| `KAFKA_TOPIC_PREFIX` | empty | Put before every topic name (the tests use `snip-test-`) |
| `BROKER_TIMEOUT_SECONDS` | `3` | How long a broker gets to answer before it counts as unreachable |
| `KAFKA_SEND_TIMEOUT_MS` | `200` | The longest a redirect waits for Kafka to confirm a click |
| `CLICK_BUFFER_SIZE` | `20000` | Clicks one API process holds while Kafka is down (about 28 MB). When it's full, a new click is dropped and counted as lost |
| `KAFKA_SLOW_SENDS_IN_A_ROW` | `3` | Slow sends in a row before Kafka counts as down |
| `KAFKA_RETRY_SECONDS` | `5` | While Kafka is down, redirects skip it this long |
| `CLICK_BATCH` | `200` | Clicks the writer saves per INSERT (FR-MQ5) |
| `PROCESSED_EVENTS_DAYS` | `30` | How long "already done" marks are kept. Keep it longer than any retry or replay |
| `OUTBOX_RELAY_SECONDS` | `0.5` | How often the worker sends what waits in the outbox |
| `OUTBOX_KEEP_DAYS` | `7` | Sent outbox rows are deleted after this |
| `IDEMPOTENCY_HOURS` | `24` | How long an `Idempotency-Key` is remembered |

### Links, Trash and reminders

| Setting | Default | What it does |
|---|---|---|
| `TRASH_DAYS` | `30` | How long a link stays in Trash, restorable |
| `TRASH_ERASE_SECONDS` | `TRASH_DAYS` in seconds | How long the erase message waits in RabbitMQ. Only tests change it (2 s, AC22) |
| `TRASH_BACKSTOP_HOURS` | `24` | The clean-up job's safety net: erase links this long after their time if the message never came |
| `SHARE_REMINDER_HOURS` | `24` | `share.expiring` comes this long before a share ends |
| `INVITE_REMINDER_HOURS` | `6` | `invite.expiring` comes this long before an invite ends |

### Reports

| Setting | Default | What it does |
|---|---|---|
| `REPORTS_DIR` | `report_files/` in the project | Where report files are written (a shared volume in Docker). Never committed |
| `REPORT_LINK_DAYS` | `7` | A ready report can be downloaded this long; then its file is deleted |
| `REPORTS_KEEP_DAYS` | `30` | A report's row is deleted after this |
| `REPORTS_WAITING_MAX` | `5` | Reports one person may have waiting or running at once |
| `REPORT_MAX_DAYS` | `366` | The most days one click report covers |
| `REPORT_CSV_MAX_ROWS` | `500000` | Rows in one CSV file |
| `REPORT_SCHEDULE_SECONDS` | `60` | How often the worker looks for weekly reports that are due |

### System health

| Setting | Default | What it does |
|---|---|---|
| `OPS_COMPANY_DOMAIN` | empty: nobody | The email domain of the company that runs Snip (e.g. `example.com`). Only its admins see System health and get its warnings |
| `HEALTH_SAMPLE_SECONDS` | `10` | How often the worker samples every queue |
| `HEALTH_HISTORY_MINUTES` | `60` | How much history is kept, for the chart |
| `HEALTH_GROWING_MINUTES` | `5` | A work queue (or the clicks) deeper at each minute mark than at the one before, this many minutes in a row, is "growing" (FR-OPS2) |
| `HEALTH_QUIET_MINUTES` | `60` | A warning that clears and comes back within this isn't told again |

### Sign in with Google

| Setting | Default | What it does |
|---|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | empty: Google sign-in answers 503 `GOOGLE_NOT_CONFIGURED`. The secret is secret | From the project's OAuth client in Google Cloud |
| `GOOGLE_REDIRECT_URI` | `APP_BASE_URL/login/google` | Where Google sends the browser back. It must be listed exactly in Google Cloud |
| `GOOGLE_DISCOVERY_URL` | Google's own discovery document | Change it only to test against a fake Google |
| `GOOGLE_LOGIN_MINUTES` | `10` | Time to finish signing in at Google before starting again |

### Login with Snip

| Setting | Default | What it does |
|---|---|---|
| `OAUTH_ISSUER` | `APP_BASE_URL/api` | Snip's issuer: in every ID token's `iss`, and the base of the token and keys addresses. Apps check it exactly, so changing it breaks every app until they're updated |
| `OAUTH_SIGNING_KEY_FILE` | `keys/snip_signing_key.pem` | Snip's private RSA signing key, made on first use if missing. Secret: whoever has it can sign ID tokens as Snip. `keys/` is never committed |
| `OAUTH_CODE_SECONDS` | `60` | How long the one-time code handed back to an app works |
| `OAUTH_ID_TOKEN_MINUTES` | `10` | How long an ID token is valid |

### Logs

| Setting | Default | What it does |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` …; an unknown name means `INFO` |

Not in `.env.example` yet, so only their defaults apply unless set by hand: `SMTP_TIMEOUT_SECONDS`,
`KAFKA_TOPIC_PREFIX`, `BROKER_TIMEOUT_SECONDS`, `KAFKA_SEND_TIMEOUT_MS`, `CLICK_BUFFER_SIZE`,
`KAFKA_SLOW_SENDS_IN_A_ROW`, `KAFKA_RETRY_SECONDS`, `CLICK_BATCH`, `PROCESSED_EVENTS_DAYS`, `EMAIL_PREFETCH`,
`RABBIT_RETRY_SECONDS`, `IDEMPOTENCY_HOURS`, `GOOGLE_DISCOVERY_URL` and `GOOGLE_LOGIN_MINUTES`.

## What `JWT_SECRET` protects

| Use | Code | If the secret changes |
|---|---|---|
| The CSRF value (`snip_csrf`) | `services/auth/sessions.py` | the cookie is only made at sign-in, so every change from a signed-in browser fails with 403 `CSRF_FAILED` until it gets a new session |
| Sign-in code hashes | `services/auth/otp.py` | codes already sent stop working |
| Sealed email values | `services/notify/mailer.py` | queued emails can't be opened: they fail for good, without retries, and go to `email.send.dlq` |
| The Google sign-in cookie | `services/auth/google_login_cookie.py` | a Google sign-in under way must start again |
| Click IP hashes | `services/links/clicks.py` | the same visitor gets a new hash, so someone who clicked before counts as a new unique visitor after |

Sessions themselves are stored as SHA-256 hashes and don't depend on it. Change it only on purpose, with the API
and the worker together.

## The web app, XYZ and Docker

- **The web app** (`frontend/`) reads one setting, `API_URL` (default `http://127.0.0.1:8000`), in
  `frontend/next.config.ts`: where `/api/*` is forwarded. In Docker it's a build argument (`http://api:8000`).
- **XYZ** (`xyz/`, the example app that uses Login with Snip) reads `xyz/.env.local`, made from the committed
  `xyz/.env.example`, in `xyz/src/lib/config.ts`: `SNIP_ISSUER` (Snip's `OAUTH_ISSUER`), `SNIP_CLIENT_ID`,
  `SNIP_CLIENT_SECRET` (secret), `XYZ_SESSION_SECRET` (secret) and `XYZ_BASE_URL` (default
  `http://localhost:3002`). Its redirect address is `XYZ_BASE_URL/login/snip`, which must be listed on its project.
  `xyz/.env.local` is never committed.
- **Docker** (`docker-compose.yml`) sets the addresses inside its network (Redis, Kafka, the mail catcher, the
  report-files volume), `TRUSTED_PROXIES` to the web container's fixed address, and passes through
  `REDIRECT_MODE`, `RATE_LIMIT_BACKEND`, `INVITE_RESEND_SECONDS`, `OPS_COMPANY_DOMAIN` and the Google pair from the
  shell. `SNIP_API_PORT`, `SNIP_WEB_PORT` and `SNIP_MAIL_PORT` move its published ports; every port is bound to
  127.0.0.1. Its secrets are made per machine, kept in volumes, and gone with `docker compose down -v`.

## Adding a setting

1. Add it to `config.py` with a default and a comment that says what it does and why the default is what it is.
2. Add the key to `.env.example`, with a placeholder (never a real value).
3. If tests need another value, set it in `tests/conftest.py`; if Docker does, in `docker-compose.yml`.
4. Add it to this page.
