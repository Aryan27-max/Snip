# Overview: what Snip is and where it stands

_Checked against commit `121692a` on 2026-12-23._

## What Snip is

Snip is a link shortener for companies. A company signs up with its work email domain (`example.com`) and invites its
team. People keep short links in **workspaces**, share them, print them as QR codes and see who clicked. Anyone on
the internet can open a short link: `GET /<code>` answers with a 302 to the destination at once, and the click is
counted in the background.

Snip is also an **OpenID Connect provider** ("Login with Snip"): a company can register its own apps in **Snip
Cloud**, and those apps can then sign people in with their Snip accounts. `xyz/` is an example of such an app.

It was built as a learning project from a product requirements document (the PRD). The PRD is the owner's and is
not in this repository; the code and these pages refer to its requirement IDs (`FR-R5`, `AC14` …) instead.

## Who uses it

**Companies are the tenants.** One company per email domain; free providers (`gmail.com` and the like) can't start
one. Every row of company data carries `company_id`, and Postgres row-level security keeps each company's rows
apart (see `architecture.md`).

**Four roles.** The rules live in one place, `MATRIX` in `middleware/permissions.py`;
`frontend/src/lib/permissions.ts` copies it to hide buttons, and `tests/org/test_roles.py` fails if the two differ.

| Role | What they do |
|---|---|
| **Admin** | Runs the company: invites people and manages them (resend, revoke, disable, enable, change role, send a reset link), Snip Cloud, the company page, the Email log and the Audit log. Admins don't see workspaces or links and make no reports. They always sign in with a password **and** an emailed code |
| **Coordinator** | Runs workspaces: creates and archives them, adds people as Member or Viewer, sees every workspace in the company, edits, shares and restores any link in the workspaces they coordinate, may use aliases of 3 characters or fewer, uses Snip Cloud, and gets the alert when a link goes over its click limit |
| **Member** | Makes links in their workspaces, and edits, shares and restores their own |
| **Viewer** | Sees the links in their workspaces and links shared with them, with their stats |

Coordinators, members and viewers see click stats and can ask for reports. Admins are the company's founders, the
people who signed it up: invites and role changes deal only in coordinators, members and viewers
(`INVITABLE_ROLES`), so nobody becomes or stops being an admin from the Users page.

**The operator.** The System health page shows every company's traffic together, so only the admins of the company
that runs Snip see it: the company whose domain is `OPS_COMPANY_DOMAIN`. If the setting is empty, nobody does.

**Outside apps.** An app registered in Snip Cloud sends people to Snip's "Allow this app?" page, then swaps a
one-time code for a signed ID token (authorization code flow with PKCE).

## What it does

The code is split into the same five areas in `routes/`, `services/` and `tests/` (see `codebase.md`).

| Area | Features | PRD IDs |
|---|---|---|
| **auth**: who you are | Company sign-up confirmed by an emailed code; sign-in by password, emailed code or Google; server-side sessions in an httpOnly cookie with a CSRF header; forgot password; Login with Snip (authorize, token, discovery document, public keys) | FR-T, FR-A |
| **org**: the company and its people | Companies by email domain; invites by emailed link; the admin's Users page; workspaces and their people; Snip Cloud; four small role-check pages | FR-T, FR-I, FR-W |
| **links**: links, redirects, clicks | Short links with custom aliases, tags, history and a 30-day Trash; the public redirect and its preview page (`/<code>+`); clicks with source, device and country; stats and CSV; sharing one link with a Viewer; QR codes; the over-limit alert | FR-L, FR-S, FR-R, FR-Q |
| **notify**: emails and notices | Every email goes through RabbitMQ with priorities and retries; the Email log with Retry; in-app notifications, each person choosing in-app and/or email | FR-EM, FR-N |
| **admin**: the back office | The Audit log; reports built in the background (PDF and CSV, weekly schedules); System health | FR-RP, FR-OPS |

Running through all of them: rate limits (FR-RL), the message brokers and the outbox (FR-MQ), doing each piece
of work exactly once (FR-ID) and delayed jobs (FR-DJ).

## The requirement IDs

The PRD numbers its functional requirements by family. A comment in the code that cites one says which rule the
code follows.

| IDs | About |
|---|---|
| FR-T1 to T5 | Tenancy: companies by domain, each company's data kept apart |
| FR-A1 to A8 | Signing up and signing in: passwords, codes, sessions, password rules |
| FR-I1 to I8 | Invites by emailed link |
| FR-W1 to W3 | Workspaces |
| FR-L1 to L6 | Links |
| FR-S1 to S5 | Sharing one link with a Viewer |
| FR-R1 to R7 | The public redirect and how clicks are recorded |
| FR-Q1 to Q4 | QR codes |
| FR-RL1 to RL5 | Rate limits |
| FR-MQ1 to MQ7 | Messaging: queues declared in code, one message shape, clicks off the request path, the click buffer, the batch writer, the outbox, dead-letter queues |
| FR-EM1 to EM6 | Sending emails with retries, and the Email log |
| FR-N1 to N5 | Notifications |
| FR-DJ1 to DJ3 | Delayed jobs: the Trash erase and reminders |
| FR-ID1 to ID3 | Doing work once: `processed_events` and `Idempotency-Key` |
| FR-RP1 to RP7 | Reports |
| FR-OPS1 to OPS2 | System health and its warnings |

The PRD's sections 3 to 12 are its "Module 2" (the product itself) and sections 13 to 19 its "Module 4" (message
queues). Its "Module 3" (Redis) has no acceptance criteria of its own; Snip has it anyway: the link cache and the
Redis rate limiter.

## The acceptance criteria and their proof

Each criterion is proved by a test or a report. Many tests carry the criterion in their name
(`test_ac14_…`), so `grep -rn "def test_ac" tests` finds them.

| AC | In short | Proved by |
|---|---|---|
| AC1 | Free email providers can't sign up; a domain that already has a company is told to ask its admin | `tests/auth/test_signup.py` |
| AC2 | The 6th wrong code kills it; a code older than 10 minutes is refused | `tests/auth/test_sessions.py` |
| AC3 | After Resend the old invite link says "replaced"; the new one works once, then "already used" | `e2e/tests/main-flows.spec.ts`, `tests/org/test_users_console.py` |
| AC4 | A disabled person's open session gets 401 on its next request | `tests/org/test_users_console.py` |
| AC5 | A Member gets 403 editing someone else's link, and the same UPDATE in plain SQL changes 0 rows | `tests/links/test_links.py`, `tests/org/test_row_level_security.py` |
| AC6 | Company B sees zero rows of company A on every list endpoint | `tests/org/test_row_level_security.py` |
| AC7 | Sharing with an invited but not yet active Viewer → 422; once active → works; after the end date → 404 | `tests/links/test_sharing_and_stats.py` |
| AC8 | `GET /<code>` → 302 to the destination; after an edit, the very next request goes to the new one | `tests/links/test_redirects.py` |
| AC9 | 1,000 redirects → exactly 1,000 click rows | `tests/links/test_click_stream.py`, `tests/links/test_redirects.py` |
| AC10 | The 301st redirect from one IP in a minute → 429 with `Retry-After`; another IP still gets 302 | `tests/links/test_redirects.py`, `tests/test_rate_limits.py` |
| AC11 | A link in Trash → 410; restored → redirects again; erased after 30 days | `tests/links/test_redirects.py`, `tests/links/test_links.py` |
| AC12 | The QR code holds the short link, not the destination | `tests/links/test_qr_and_redirect_test.py` |
| AC13 | The Module 2 load-test report: latency, throughput, connections, lock waits, dead rows, where it broke | `loadtest/report.html`, `loadtest/findings.html` |
| AC14 | With the click writer stopped, 1,000 redirects still answer 302 and wait in the queue; after a restart, exactly 1,000 rows | `tests/links/test_click_stream.py` |
| AC15 | Killing the click writer mid-batch still leaves exactly one row per click | `tests/links/test_click_stream.py` |
| AC16 | Replaying 5,000 handled messages changes no row counts | `tests/links/test_click_stream.py`, `tests/messaging/test_messaging.py` |
| AC17 | Asking for a report answers 202 in under 200 ms; it goes queued → running → ready; its download answers 410 after 7 days | `tests/admin/test_reports.py` |
| AC18 | A report build that keeps failing ends `failed`, with its message in `reports.build.dlq` | `tests/admin/test_reports.py` |
| AC19 | One share → exactly one notice, one email and one audit row, even when its event arrives twice | `tests/notify/test_notifications.py` |
| AC20 | Mail server down: retries at +10 s, +1 min, +10 min, then Failed in the dead-letter queue; Retry delivers once | `tests/notify/test_emails.py` |
| AC21 | With 500 digest emails queued, a sign-in code asked for afterwards is sent first | `tests/notify/test_emails.py` |
| AC22 | A delayed message erases a link 30 days after it went to Trash, but not a restored one | `tests/messaging/test_delayed_jobs.py` |
| AC23 | The same `Idempotency-Key` on `POST /links` twice → the same link, one row | `tests/test_idempotency.py` |
| AC24 | The Module 4 lab report: redirect p95, queue depth, every failure drill | `loadtest/module4.html`, `loadtest/findings4.html` |

AC14 to AC16 name a RabbitMQ queue for clicks, `clicks.write`. Here clicks go through the Kafka topic `clicks`
instead (a decision; see below), and the tests prove the same behaviour on Kafka.

## Where Snip differs from the PRD

Each of these was decided on purpose ([`decisions.md`](decisions.md) gives the reasons in full).

| The PRD says | Snip has |
|---|---|
| A React + Vite frontend | Next.js |
| Postgres 16 | Postgres 18 |
| A RabbitMQ queue for clicks | Kafka for clicks; RabbitMQ for emails, notifications, the audit log, reports and delayed jobs |
| A fixed-window rate limit in Postgres | A sliding window (it also catches a burst across a minute boundary), counted in Redis by default; `RATE_LIMIT_BACKEND=postgres` uses the `rate_limits` table |
| The redirect reads Postgres and saves the click before the 302 | That is `REDIRECT_MODE=postgres`. The default, `redis`, caches links in Redis and sends clicks to Kafka |
| Some API paths and table names | Different names for the same things: `/auth/activate` and `magic_links` for invites, `login_otps` for codes, `companies.domain`, `users.is_active` |
| Admins may turn on a second step | Admins always need a password and an emailed code |
| A "spike" alert at 5 times a link's normal rate | The alert fires when a link hits its 5,000-a-minute limit, at most once an hour: Snip keeps no normal rate per link |
| Nothing about these | Additions: Login with Snip and Snip Cloud, Sign in with Google, the System health page limited to the operator's admins |

## Where it stands

- **Built** from 2026-12-11 to 2026-12-23, in 26 phases. All 24 acceptance criteria pass; 774 backend tests pass.
- **Under load** (one laptop, 1,000 simulated users for 5 minutes): 6,530 requests a second, p95 221 ms (761 ms when
  every click went to Postgres), and 0 of 1,945,601 clicks lost. All 7 failure drills pass: Postgres, RabbitMQ or
  Kafka down for 60 s, a full click buffer, the click writer killed mid-batch, a sign-in code during a 500-email
  blast, and the mail server down.
- **Known limit:** at full load, a Kafka outage longer than about 12 seconds fills each API process's click buffer
  (20,000 clicks); clicks after that are counted as lost and logged, never dropped silently.
  [`known-limits.md`](known-limits.md) lists the rest.
- **The 22 migrations are kept on purpose**, to show how the database grew. Never squash or rewrite them.
