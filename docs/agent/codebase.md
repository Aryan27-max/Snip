# The codebase: every folder, its files, and the conventions

_Checked against commit `121692a` on 2026-12-23._

Every file git tracks is named below, except the load-test result files, which are grouped by folder. Every Python
file starts with a docstring that says what it does and why, often with the PRD IDs it follows and the phase that
built it: read it before you change the file.

## The layout

```text
main.py, worker.py, config.py   the API, the worker, the settings
middleware/   runs on every request: who is signed in, permissions, errors, logs
routes/       the API's addresses, split by area
services/     the real work, split by area (the worker uses it too)
database/     the tables and the connections to Postgres and Redis
alembic/      the database migrations, 0001 to 0022
templates/    emails and the simple HTML pages the API serves
tests/        the backend tests, split by area like routes/ and services/
frontend/     the Snip web app (Next.js)
xyz/          an example outside app that uses Login with Snip (Next.js)
e2e/          browser tests (Playwright)
loadtest/     the load tests and failure drills, on a throwaway setup
docker/       container start-up helpers
docs/         these pages (agent/) and the simpler ones (human/)
.github/      CI: the workflow GitHub runs on every push to main and every pull request
```

## The areas

`routes/`, `services/` and `tests/` share their folder names, so one feature sits in folders of the same name. The
folders have no `__init__.py`: they are namespace packages (`from services.links import clicks`).

| Area | Means | `routes/` | `services/` | `tests/` | Web app pages |
|---|---|---|---|---|---|
| `auth` | Who you are | `auth`, `signup`, `password`, `google_auth`, `oauth`, `oauth_token`, `oidc` | `passwords`, `sessions`, `otp`, `magic_link`, `pages`, `google_oidc`, `google_id_token`, `google_login_cookie`, `oauth_authorize`, `oauth_token`, `signing_keys` | `test_signup`, `test_sessions`, `test_google`, `test_authorize`, `test_token`, `test_discovery` | `signup`, `login`, `admin/login`, `login/google`, `forgot-password`, `auth/activate`, `auth/reset-password`, `oauth/authorize` |
| `org` | The company and its people | `companies`, `users`, `invites`, `workspaces`, `rbac`, `cloud` | `users`, `cloud_projects`, `public_domains` | `test_roles`, `test_row_level_security`, `test_users_console`, `test_workspaces`, `test_cloud` | `admin/users`, `admin/company`, `workspaces`, `cloud` |
| `links` | Links, redirects, clicks | `links`, `link_stats`, `link_sharing`, `link_qr`, `redirects` | `links`, `redirects`, `clicks`, `stats`, `alerts`, `qr`, `destination_check` | `test_links`, `test_redirects`, `test_click_stream`, `test_qr_and_redirect_test`, `test_sharing_and_stats` | `links`, `links/[id]`, `trash`, `shared` |
| `notify` | Emails and notices | `notifications`, `emails` | `mailer`, `email_worker`, `notifications` | `test_emails`, `test_notifications` | `notifications`, `admin/emails` |
| `admin` | The back office | `audit`, `reports`, `system_health` | `audit`, `reports`, `report_pdf`, `system_health` | `test_health`, `test_reports`, `test_system_health` | `admin/audit`, `reports`, `admin/system` |
| `messaging` | Kafka and RabbitMQ | | `events`, `kafka`, `rabbit`, `brokers`, `outbox`, `processed_events`, `delayed` | `test_messaging`, `test_delayed_jobs`, `test_rabbit_outage` | |
| `lab` | The load-test tools | | | `test_lab_drills`, `test_lab_switch` | |

Files used by several areas stay at the top of their folder: `routes/validators.py`; `services/rate_limit.py`,
`services/idempotency.py`, `services/cleanup.py`; `tests/conftest.py`, `tests/helpers.py`,
`tests/test_rate_limits.py`, `tests/test_idempotency.py`.

Two judgment calls: reports sit in `admin` (the back office) although coordinators, members and viewers are the
ones who ask for them; and the admin's Email log route is `routes/notify/emails.py`, because it is about emails.

## The root folder

| File | What it's for |
|---|---|
| `main.py` | Starts the API: makes the FastAPI app, adds the error handlers and the request logger, plugs in every router (the redirect last), connects the brokers, and serves `/health` |
| `worker.py` | Starts the background worker: the timed jobs and the RabbitMQ consumers |
| `config.py` | Reads every setting from `.env` once, so the rest of the code says `config.X`. Bad values stop the start with a clear error |
| `requirements.txt` | The Python packages the app needs: the readable list, with the lowest version of each |
| `requirements-dev.txt` | Adds pytest, and zxing-cpp to decode QR codes in the tests |
| `requirements.lock` | Every package `requirements.txt` brings, at one exact version: what the `Dockerfile` installs ([`testing.md`](testing.md), "The lock files") |
| `requirements-dev.lock` | The same for `requirements-dev.txt`: what CI and your `.venv` install |
| `pytest.ini` | Test settings (`-q` is already on) |
| `alembic.ini` | Alembic's settings |
| `.env.example` | Every setting with a safe example value. Copy it to `.env` and fill it in |
| `Dockerfile` | Builds the API image from `requirements.lock`; the worker and the migration step run from the same image |
| `docker-compose.yml` | The whole stack on one machine: Postgres, Redis, RabbitMQ, Kafka, Mailpit, the migrations, the API, the worker and the web app |
| `.dockerignore` | What never goes into an image: secrets, local data, what the image doesn't need |
| `.gitignore` | What git never stores (see "Only on your machine" below) |
| `README.md` | The front page of the repository |
| `AGENTS.md` | The short entry point for AI coding agents; it points here |
| `LICENSE` | The project's license |
| `.vscode/settings.json` | Makes VS Code's terminal load `.env` |
| `.github/workflows/ci.yml` | CI: the backend tests against real Postgres, Redis, RabbitMQ and Kafka, and the web app's lint and build ([`testing.md`](testing.md), "CI") |

## alembic/: the database, change by change

`alembic upgrade head` runs the migrations a database hasn't had yet, as the tables' owner
(`MIGRATIONS_DATABASE_URL`, `alembic/env.py`). Never edit or delete one: add a new one
([`migrations.md`](migrations.md)).

| File | What it changed |
|---|---|
| `env.py` | How Alembic connects to Postgres |
| `script.py.mako` | The template a new migration starts from |
| `versions/0001_initial_schema.py` | The first tables: companies, roles, users, codes, emailed links |
| `versions/0002_google_sub.py` | Which Google account belongs to which person |
| `versions/0003_snip_cloud_oauth.py` | Login with Snip: apps, their redirect addresses, one-time codes |
| `versions/0004_oauth_consents.py` | Who already pressed "Allow" for an app |
| `versions/0005_oauth_code_scope.py` | What each one-time code may ask for |
| `versions/0006_rename_roles.py` | Renames the roles to Admin, Coordinator, Member and Viewer |
| `versions/0007_work_email_accounts.py` | One work email per account |
| `versions/0008_sessions_and_code_purposes.py` | Server-side sessions, and codes with one purpose each |
| `versions/0009_admin_console_users.py` | The Users page: invite status, disabling people |
| `versions/0010_rate_limits.py` | The `rate_limits` table, for the Postgres backend |
| `versions/0011_row_level_security.py` | Row-level security on every company table, and `snip_app`, the app's own database role |
| `versions/0012_workspaces.py` | Workspaces and their members |
| `versions/0013_links.py` | Short links and their history; the shape a code must have |
| `versions/0014_clicks.py` | Clicks, and `snip_link_by_code()`, the redirect's lookup |
| `versions/0015_shares_and_alerts.py` | Sharing one link with a Viewer, and the over-limit alert |
| `versions/0016_processed_events.py` | Which messages each consumer has handled |
| `versions/0017_clicks_event_id.py` | Each click keeps its Kafka message's id, so a click read twice is saved once |
| `versions/0018_email_log.py` | Every email attempt |
| `versions/0019_idempotency_keys.py` | `Idempotency-Key`: the same POST sent twice makes one link |
| `versions/0020_outbox_notifications_audit.py` | The outbox, notifications, notification choices and the audit log |
| `versions/0021_reports.py` | Reports and weekly report schedules |

## database/: tables and connections

| File | What it's for |
|---|---|
| `models.py` | Every table as a SQLAlchemy class |
| `db.py` | The engine (a pool of 20 connections, no overflow, 3 s to connect) and `get_db`, one session per request |
| `tenant.py` | Tells Postgres who is asking (company, person, role) in every transaction, so row-level security can filter every query; `snip_find()` lookups before sign-in |
| `redis.py` | The Redis client (one per event loop), `redis_ok()`, the worker's heartbeat key |
| `app_role.py` | One-time setup: gives `snip_app` a password (Postgres only ever sees its hash) and points `.env` at it |

## middleware/: runs on every request

| File | What it's for |
|---|---|
| `auth.py` | Password hashing (bcrypt, with a decoy check so a missing account takes as long), `get_current_user` (session cookie, CSRF, per-person limit) |
| `permissions.py` | `Action`, `MATRIX` (which role may do what), `can()`, `require()`, `sees_system_health()` |
| `errors.py` | `AppError`, `unexpected()`, and the handlers that give every error one JSON shape |
| `logs.py` | How log lines look; quiets the Kafka library when it repeats itself |

## routes/: the API's addresses

A route reads the input, checks the permission, runs the request's steps (calling services for the shared rules)
and commits. [`api.md`](api.md) lists every route.

| File | What it's for |
|---|---|
| `validators.py` | Input rules several routes share: email, password, names |
| `auth/auth.py` | Sign in (password, code, or both), resend, "who am I", sign out, sign out everywhere |
| `auth/signup.py` | A company's first admin signs up, confirmed by an emailed code |
| `auth/password.py` | Forgot password, and choosing a new password from a reset link |
| `auth/google_auth.py` | Sign in with Google |
| `auth/oauth.py` | Login with Snip, step 1: the backend of the "Allow this app?" page |
| `auth/oauth_token.py` | Login with Snip, step 2: an app swaps its one-time code for an ID token |
| `auth/oidc.py` | The discovery document and the public keys that make Snip a sign-in provider |
| `org/companies.py` | Your company, and "which company owns this email domain?" |
| `org/users.py` | The admin's Users page: list, resend, revoke, invite again, change role, disable, enable, reset link |
| `org/invites.py` | Inviting people (with a live email preview), and an invited person activating their account |
| `org/workspaces.py` | Workspaces and their people |
| `org/rbac.py` | Four tiny pages, one per role, to check the role rules |
| `org/cloud.py` | Snip Cloud: apps, their secrets, redirect addresses and members |
| `links/links.py` | Links: create, list, alias check, edit, change owner, Trash, restore |
| `links/link_stats.py` | Click stats, CSV files and limit alerts |
| `links/link_sharing.py` | Sharing one link with a Viewer, and "Shared with me" |
| `links/link_qr.py` | QR codes (PNG, SVG) and "Test the redirect" |
| `links/redirects.py` | The public redirect `GET /{code}`, its preview page, and its 404, 410, 429 and 503 answers |
| `notify/notifications.py` | The Notifications page, and each person's in-app and email choices |
| `notify/emails.py` | The admin's Email log, and Retry |
| `admin/audit.py` | The admin's Audit log |
| `admin/reports.py` | Asking for a report, its progress, downloading it, cancelling, stopping a schedule |
| `admin/system_health.py` | The System health page's numbers |

## services/: the real work

| File | What it's for |
|---|---|
| `rate_limit.py` | The rules, the sliding-window check in Redis or Postgres, and `client_ip()` |
| `idempotency.py` | `Idempotency-Key`: remembers a request's answer so a repeat gets the same one |
| `cleanup.py` | Deletes rows that can never be used again; the worker runs it every 5 minutes |
| `auth/passwords.py` | What makes a password acceptable: length, common, breached, contains your name or company |
| `auth/sessions.py` | Sessions: the cookie, the hashed row, the CSRF value, when a session ends |
| `auth/otp.py` | Makes and checks the emailed 6-digit codes |
| `auth/magic_link.py` | Makes and checks the secret in invite and reset links |
| `auth/pages.py` | The HTML pages the API serves: the short-link pages and the pages emailed links open |
| `auth/google_oidc.py` | Talks to Google for Sign in with Google |
| `auth/google_id_token.py` | Checks Google's ID token before trusting it |
| `auth/google_login_cookie.py` | The signed cookie that remembers a Google sign-in while you're at Google |
| `auth/oauth_authorize.py` | Login with Snip, step 1: checks an app's request, hands back a one-time code |
| `auth/oauth_token.py` | Login with Snip, step 2: swaps the code for a signed ID token |
| `auth/signing_keys.py` | The RSA key pair Snip signs ID tokens with (made on first use if missing) |
| `org/users.py` | Small helpers about people that several routes need |
| `org/cloud_projects.py` | Snip Cloud helpers: client ids, secrets, lookups |
| `org/public_domains.py` | Free email providers that can't start a company |
| `links/links.py` | The rules for a link's code, destination and tags; the reserved words |
| `links/redirects.py` | Which link a code means: the Redis cache, then Postgres |
| `links/clicks.py` | What a click records, sending it to Kafka, the buffer, and the worker's click writer |
| `links/stats.py` | Click stats and CSV files |
| `links/alerts.py` | The alert when a link goes over 5,000 clicks a minute |
| `links/qr.py` | Draws QR codes (PNG and SVG) |
| `links/destination_check.py` | "Does the destination answer?", safely: never opens private or local addresses |
| `notify/mailer.py` | Puts emails on RabbitMQ with their priority, sealed; sends directly if RabbitMQ is down |
| `notify/email_worker.py` | Takes emails off RabbitMQ, sends them over SMTP, logs every try, retries |
| `notify/notifications.py` | Turns events into in-app notices and emails, by each person's choice |
| `admin/audit.py` | One audit row per event |
| `admin/reports.py` | Reports: asking, building in the background, retries, the weekly schedule |
| `admin/report_pdf.py` | Draws the PDF report (a chart and tables) |
| `admin/system_health.py` | Reads every queue's numbers, keeps an hour of history, raises warnings |
| `messaging/events.py` | The one shape every message has |
| `messaging/kafka.py` | The click topic, the producer, and "is Kafka down?" |
| `messaging/rabbit.py` | RabbitMQ's exchanges, queues, retries, dead letters, publishing and consumers |
| `messaging/brokers.py` | Prepares and checks both brokers, so `main.py` and `worker.py` stay short |
| `messaging/outbox.py` | The outbox: `emit()` inside a transaction, and the relay |
| `messaging/processed_events.py` | Does a message's work once, however often it arrives |
| `messaging/delayed.py` | Work for later without cron: the Trash erase and reminders |

## templates/: emails and simple pages

| File | What it's for |
|---|---|
| `otp_email.html` | The email with a 6-digit code |
| `invite_email.html` | "You're invited", with the activation link |
| `welcome_email.html` | "Your account is active", with the email to sign in with |
| `reset_email.html` | The "choose a new password" link an admin sends |
| `password_changed_email.html` | "Your password was changed" |
| `notice_email.html` | An in-app notice, sent as an email to people who chose email |
| `digest_email.html` | A summary of your links' clicks |
| `set_password_page.html` | The page an invite or reset link opens |
| `link_invalid.html` | "This link doesn't work any more", and why |
| `short_link_page.html` | The short-link pages: unknown code, in Trash, too many requests, unavailable |
| `link_preview.html` | The preview page: a short link with `+` at the end shows where it goes |

## tests/: the backend tests

Each run makes its own throwaway database, uses Redis database 15, the RabbitMQ vhost `snip_test` and Kafka topics named
`snip-test-…`; before every test the tables are emptied and refilled with the same small world.
[`testing.md`](testing.md) explains it all.

| File | What it tests |
|---|---|
| `conftest.py` | The shared setup above |
| `helpers.py` | Small tools the tests share: run SQL, sign someone in, read an emailed code |
| `test_rate_limits.py` | Rate limits; every test runs twice, on Redis and on Postgres |
| `test_idempotency.py` | `Idempotency-Key` on creating links |
| `auth/test_signup.py` | Sign-up, one work email per account |
| `auth/test_sessions.py` | Sessions and sign-in hardening |
| `auth/test_google.py` | Sign in with Google, with Google faked |
| `auth/test_authorize.py` | Login with Snip, step 1 |
| `auth/test_token.py` | Login with Snip, step 2 |
| `auth/test_discovery.py` | The discovery document and public keys |
| `org/test_roles.py` | The four roles; the backend and frontend matrices match |
| `org/test_row_level_security.py` | Companies can't see each other's data, checked with plain SQL too |
| `org/test_users_console.py` | The admin's Users page |
| `org/test_workspaces.py` | Workspaces |
| `org/test_cloud.py` | Snip Cloud |
| `links/test_links.py` | Links |
| `links/test_redirects.py` | The public redirect, in both modes |
| `links/test_click_stream.py` | Clicks through Kafka, the buffer, Kafka slow or down |
| `links/test_qr_and_redirect_test.py` | QR codes and "Test the redirect" |
| `links/test_sharing_and_stats.py` | Sharing, stats and CSV |
| `notify/test_emails.py` | Emails through RabbitMQ: priority, retries, the Email log |
| `notify/test_notifications.py` | Events, the outbox, notifications, the audit log |
| `messaging/test_messaging.py` | Queues, the message shape, work done once |
| `messaging/test_delayed_jobs.py` | Delayed jobs |
| `messaging/test_rabbit_outage.py` | RabbitMQ going away and coming back |
| `admin/test_health.py` | `/health` |
| `admin/test_reports.py` | Reports |
| `admin/test_system_health.py` | The System health page and its warnings |
| `lab/test_lab_drills.py` | The failure drills' safety guards |
| `lab/test_lab_switch.py` | The drills' cut-off switch |

## frontend/: the Snip web app

Next.js 16 with the App Router. **This Next.js differs from older ones**: read the guide in
`frontend/node_modules/next/dist/docs/` before writing frontend code (`next dev` writes a note saying so into
`frontend/AGENTS.md`). Settings files: `package.json`, `package-lock.json`, `next.config.ts` (forwards `/api/*`
to the API; no framing of `/oauth/*`), `tsconfig.json`, `eslint.config.mjs`, `components.json` (shadcn),
`Dockerfile`, `.dockerignore`, `.gitignore`. `public/` holds `logo.png`, `logotext.png` and `cloud.png`.

**`src/app/`: one folder per page; the folder path is the page's address.**

| File | The page |
|---|---|
| `layout.tsx`, `globals.css` | The frame around every page (fonts, title), and the colours and base styles |
| `icon.png`, `cloud/icon.png` | Browser-tab icons |
| `page.tsx` | `/`: sends you to Home, or to sign in |
| `signup/page.tsx` | Create your company; you become its admin |
| `login/page.tsx`, `admin/login/page.tsx` | Sign in, and the admin's sign-in |
| `login/google/page.tsx` | Where Google sends you back |
| `forgot-password/page.tsx` | Forgot password |
| `auth/activate/page.tsx`, `auth/reset-password/page.tsx` | Opened from an invite or reset email: set a password |
| `home/page.tsx`, `account/page.tsx` | Home after signing in, and who you are |
| `links/page.tsx`, `links/[id]/page.tsx` | Your links, and one link (details, stats, QR, sharing, history) |
| `trash/page.tsx`, `shared/page.tsx` | Links in Trash, and links shared with you |
| `workspaces/page.tsx`, `workspaces/new/page.tsx`, `workspaces/[id]/page.tsx` | Workspaces |
| `notifications/page.tsx`, `reports/page.tsx` | Notifications and your choices; reports |
| `cloud/page.tsx`, `cloud/new/page.tsx`, `cloud/projects/[clientId]/page.tsx` | Snip Cloud |
| `oauth/authorize/page.tsx` | "Allow this app to sign you in?" |
| `admin/users/page.tsx`, `admin/users/new/page.tsx`, `admin/company/page.tsx` | People, inviting someone, the company |
| `admin/emails/page.tsx`, `admin/audit/page.tsx`, `admin/system/page.tsx` | Email log, Audit log, System health |

**`src/components/`**: `AppShell.tsx` (every signed-in page: the sidebar and the page), `AuthCard.tsx`,
`LoginFlow.tsx`, `SetPasswordFlow.tsx`, `GoogleButton.tsx`, `GoogleCallback.tsx`, `WorkspaceHint.tsx`,
`DialScene.tsx` (the three.js picture beside sign-in), `LinksTable.tsx` (Links and Trash), `NewLinkForm.tsx`,
`LinkDetailView.tsx`, `LinkStats.tsx`, `LinkQr.tsx`, `LinkSharing.tsx`, `SharedWithMe.tsx`, `ExportToReports.tsx`,
`WorkspaceDetail.tsx`, `PeoplePicker.tsx`, `CloudProject.tsx`, `CopyValue.tsx`, `OAuthAuthorize.tsx`, and in `ui/`:
`index.tsx` (the logo and small blocks), `auth-ui.tsx` (sign-in form controls, the 6-box code input),
`theme-toggle.tsx`, `typewriter.tsx`.

**`src/lib/`**: `api.ts` (every API call: the CSRF header, the error shape), `session.ts` and `useSession.ts` (who is
signed in), `permissions.ts` (the backend's matrix, copied), `rules.ts` (password and domain rules shared by
screens), `links.ts`, `workspaces.ts`, `notifications.ts`, `reports.ts`, `cloud.ts` (the shapes each API area
returns), `google.ts`, `theme.ts`, `useReducedMotion.ts`, `utils.ts` (`cn()`).

## xyz/: an example outside app

| File | What it's for |
|---|---|
| `src/app/page.tsx` | The front page: one "Login with Snip" button |
| `src/app/login/start/route.ts` | Starts the sign-in: the PKCE secret, `state` and `nonce`, then off to Snip |
| `src/app/login/snip/route.ts` | Snip sends the browser back here: swap the code, check the ID token |
| `src/app/welcome/page.tsx` | "You're signed in", with who you are |
| `src/app/logout/route.ts` | Signs out of XYZ only; the Snip session stays |
| `src/app/layout.tsx`, `src/app/globals.css` | The frame and the styles |
| `src/lib/snip.ts` | Talking to Snip: discovery, the authorize address, the token swap, checking the ID token |
| `src/lib/session.ts`, `src/lib/signed-cookie.ts` | XYZ's own cookies, signed so nobody can edit them |
| `src/lib/config.ts` | XYZ's settings, read on the server only |
| `tests/id-token.test.ts`, `tests/signed-cookie.test.ts` | The ID-token check attacked from every side, and the signed cookies |
| `.env.example` | XYZ's settings; copy it to `.env.local` (the client secret lives there) |

Also `package.json`, `package-lock.json`, `next.config.ts` (port 3002), `tsconfig.json`, `eslint.config.mjs`,
`.gitignore`, and Snip's logo for the button in `public/` (`snip-mark.png`, `snip-wordmark.png`).

## e2e/: browser tests

`tests/main-flows.spec.ts` (sign up, invite, activate, make a link, open it, sign out and in), `tests/mailpit.ts`
(reads Snip's emails from Mailpit to get codes and links), `playwright.config.ts`, `package.json`,
`package-lock.json`, `.gitignore`.

## loadtest/: load tests and failure drills

Everything here runs against a throwaway setup: the database `snip_load`, Redis database 14, the vhost
`snip_test`, the lab's own Kafka and Mailpit. `env.py` refuses anything else. [`load-lab.md`](load-lab.md) explains it.

| File | What it's for |
|---|---|
| `env.py` | Runs a command pointed at the throwaway setup, and refuses anything else |
| `seed.py`, `seed_people.py` | Fill the throwaway database with 1,000 links, and with the people the drills need |
| `load.py` | The load generator: `GET /<code>` as fast as it can |
| `monitor.py` | Records what Postgres does during a run: connections, locks, dead rows |
| `limiter_log.py` | Counts the rate-limit checks that were too slow |
| `run_all.sh` | Runs the Module 2 and 3 load tests one after another |
| `report.py`; `report.html`, `findings.html` | Builds the Module 2 and 3 report; the report and its written findings |
| `lab.py` | Starts and stops the Module 4 lab's own Kafka, Mailpit and cut-off switches |
| `switch.py` | A cut-off switch: drops every connection to a service, like pulling its plug |
| `drills.py` | The Module 4 failure drills: break one thing under traffic, check nothing is lost |
| `report4.py`; `module4.html`, `findings4.html` | Builds the Module 4 report; the report and its written findings |
| `results/postgres/`, `results/redis/` | Every Module 2 and 3 run's numbers (JSON) |
| `results/module4/`, `results/module4/phase23/` | Run 4 and each drill; `phase23/` holds the runs from before the Phase 25 click fixes |

## docker/: container start-up helpers

| File | What it's for |
|---|---|
| `make_secrets.py` | On the first `docker compose up`, makes every secret (database passwords, keys) into Docker volumes |
| `entrypoint.sh` | Every API-image container starts here: turns those secret files into settings, then runs its command |
| `set_app_password.py` | After the migrations, gives `snip_app` its password (Postgres only gets its hash) |

## Only on your machine

Git ignores these, and they must stay out of every commit:

| Path | What it is |
|---|---|
| `.env`, `xyz/.env.local` | The real settings and secrets. `.env.example` files are the templates |
| `keys/` | `snip_signing_key.pem`, which signs Login with Snip ID tokens |
| `backups/` | Database dumps (they hold password hashes) |
| `report_files/` | Built reports: company data |
| `doc/` | The owner's personal notes |
| `CLAUDE.md`, `.claude/` | Local agent settings (`CLAUDE.md` imports `AGENTS.md`) |
| `graphify-out/` | A code graph some local agents use |
| `frontend/AGENTS.md`, `xyz/AGENTS.md` | Written by `next dev` |
| `.venv/`, `node_modules/`, `.next/`, `__pycache__/`, `.pytest_cache/` | Installed packages, builds and caches |

## Conventions

- **Layers.** Routes stay as thin as they can: a rule or a query that a second route or the worker needs moves to
  `services/`.
- **A route** looks like this (`routes/links/links.py`, shortened):

  ```python
  can_create = require(Action.CREATE_LINK)  # coordinators, members

  @router.post("", status_code=201)
  async def create_link(body: LinkIn, request: Request, me: User = Depends(can_create), db: AsyncSession = Depends(get_db)):
      try:
          claimed = await idempotency.claim(db, request, me, "POST /links", body)
          ...                                          # check the input with services, add the Link row
          await record(db, link, me, "created", {...}) # its history row, and its event in the outbox
          await db.commit()                            # the link, its history and its event: all or nothing
          await forget(code)                           # after the commit: drop a cached "no such code"
          return answer
      except AppError:
          raise                                        # ours: it already has its status and message
      except Exception as exc:
          raise await unexpected(db, "creating the link", exc) from exc
  ```

- **Errors** are `AppError(status, "UPPER_SNAKE_CODE", "A sentence that says what to do.")`. Messages are
  plain; sign-in errors are the same whatever went wrong, so they never reveal whether an account exists.
- **Permissions** come from `MATRIX`. A new action needs its row in `middleware/permissions.py`, the same row in
  `frontend/src/lib/permissions.ts`, and `tests/org/test_roles.py` keeps them equal.
- **The database** is reached through the request's session (`get_db`), which carries the company context. The few
  hot paths that use a plain connection (`engine.begin()`) call `apply_context()` first, as
  `services/links/redirects.py` and `services/links/alerts.py` do.
- **Events** are added with `outbox.emit(db, "type", company_id, payload)` inside the transaction, before its commit.
- **Settings** are read only through `config.X`. A new one goes into `config.py` and `.env.example` (and
  `docker-compose.yml` if the containers need it).
- **Logs** use `get_logger("area.name")` and never hold secrets, codes, tokens or query strings.
- **A new table** comes with `company_id`, row-level security turned on and forced, its policies, and grants to
  `snip_app`, all in a new migration, as the migrations from `0012` on do.
- **Comments** explain why, in plain words, and cite the PRD ID (`FR-R5`, `AC14`) or the phase that a rule comes
  from.
- **Tests** sit in the area folder of what they test, start from `seed()`'s small world, and use `tests/helpers.py`.

## Where to find things

| You want to … | Look at |
|---|---|
| change who may do what | `middleware/permissions.py`, `frontend/src/lib/permissions.ts`, `tests/org/test_roles.py` |
| add or change a route | `routes/<area>/`; a new router file is added in `main.py`, before the redirect router |
| change a business rule | `services/<area>/` |
| add a table or a column | a new file in `alembic/versions/`, and `database/models.py` |
| change what each company can see | the policies in the migrations from `0011` on, and `database/tenant.py` |
| add a setting | `config.py`, `.env.example` |
| add an event, or a new listener | `outbox.emit()` where the change happens; a queue and binding in `services/messaging/rabbit.py`; the consumer in `worker.py` (`CONSUMERS`) |
| add a timed job | `worker.py` (`JOBS`) |
| send a new kind of email | `templates/`, and `KINDS` in `services/notify/mailer.py` |
| change the redirect or click counting | `routes/links/redirects.py`, `services/links/redirects.py`, `services/links/clicks.py` |
| change a rate limit | the rules at the top of `services/rate_limit.py` |
| add a page | `frontend/src/app/<address>/page.tsx`; the sidebar is in `frontend/src/components/AppShell.tsx` |
| change the error shape | `middleware/errors.py`, and `frontend/src/lib/api.ts`, which reads it |
| change the containers | `docker-compose.yml`, `Dockerfile`, `docker/`, `frontend/Dockerfile` |
| add or update a Python package | `requirements.txt` or `requirements-dev.txt`, then both lock files ([`testing.md`](testing.md), "The lock files") |
| change what CI runs | `.github/workflows/ci.yml` |
| measure performance or test an outage | `loadtest/`, never against the real database |
