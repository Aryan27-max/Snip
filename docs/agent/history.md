# How Snip grew

_Checked against commit `121692a` on 2026-12-24._

Snip was built in steps, and the steps are still visible: in the 46 commits, in the 22 migrations (never squashed,
on purpose: [`migrations.md`](migrations.md)), and in the `Phase N` notes at the top of many files and tests. This
page tells that story, so old names, old notes and odd corners of the code make sense.

| When (2026) | Phases | What came | Migrations |
|---|---|---|---|
| 11–14 Dec | before the phases | a sign-in service: password and emailed code, reset links, Google, Login with Snip, Snip Cloud, the web app, XYZ | `0001`–`0005` |
| 14–16 Dec | 0–13 (Module 2, with Module 3's Redis) | tenancy and roles, sessions, the Users page, rate limits, row-level security, workspaces, links, the redirect, sharing and stats, QR codes, the scaling lab, Docker and e2e | `0006`–`0015` |
| 22 Dec | 14–23 (Module 4) | Kafka for clicks; RabbitMQ for emails, events, delayed jobs and reports; the outbox; idempotency keys; the worker; System health; the failure drills | `0016`–`0021` |
| 23 Dec | 24–26 | subfolders, the click fixes, the re-runs | none |
| from 24 Dec | 27–33 | these docs | none |

## Before the phases: a sign-in service (11–14 Dec)

The project began as "Alpha Auth", a FastAPI and Postgres sign-in service, and became Snip on top of it:

- A company registered, and its admin invited people by link. Each person had a username, a personal email and a
  company email the app made for them.
- Sign-in was two steps: a password, then a 6-digit code by email. A forgotten password went through a reset link.
- Four roles, then named admin, maintainer, user and viewer, with test routes for each.
- Sign in with Google (code flow with PKCE, state and nonce).
- Snip as an OpenID Connect provider: an RS256 signing key, discovery and JWKS, Snip Cloud projects (client
  secrets, redirect addresses, members), the authorize page with consent, and the token endpoint.
- The Next.js app, and XYZ, the example app that signs in with Snip.
- The first tests: attacks on discovery, Snip Cloud, authorize and the token, on a throwaway database.

The `Phase 1` to `Phase 4` notes in `tests/auth/test_discovery.py` and `tests/auth/test_token.py` come from this
build's own numbering, not Module 2's.

## Module 2: Phases 0 to 13 (14–16 Dec)

The PRD's Module 2 turned the sign-in service into a link shortener for companies:

| Phase | Built | Proves |
|---|---|---|
| 0 | `/health` for Postgres, Redis and the worker | |
| 1 | the PRD's four roles (Admin, Coordinator, Member, Viewer: migration `0006` renamed two) and the permission table | |
| 2 | one work email per account, on the company's domain (`0007` merged the three addresses); sign-up | AC1 |
| 3 | server-side sessions with a CSRF cookie, one live code per purpose, stricter passwords | AC2 |
| 4 | the admin console's Users page: invite, resend, disable, reset | AC3, AC4 |
| 5 | rate limits, in Redis or Postgres (every test runs on both) | AC10 |
| 6 | row-level security: the `snip_app` role and a policy on every table with company data | AC5, AC6 |
| 7 | workspaces and their members | |
| 8 | links, with history | AC5 |
| 9 | the public redirect, in two modes: exactly the PRD (`postgres`), or Module 3's Redis cache and click queue (`redis`) | AC8, AC9, AC11 |
| 10 | sharing one link with a Viewer, click stats and CSV, click-limit alerts | AC7 |
| 11 | QR codes and "Test the redirect" | AC12 |
| 12 | the scaling lab: five load runs and a report | AC13 |
| 13 | the Docker compose stack (generated secrets, non-root containers, ports on `127.0.0.1` only) and the Playwright tests | |

Phase 12 found that, under heavy load, rate-limit checks timed out and let visitors through unchecked, and that
the fixed one-minute window let twice the limit through around the minute's end. Three fixes followed: skipped
checks are counted and shown on `/health`, Redis got a larger pool that waits instead of failing, and the limiter
became a sliding window ([`load-lab.md`](load-lab.md)). The sliding window stayed: [`decisions.md`](decisions.md).

## Module 4: Phases 14 to 23 (22 Dec)

| Phase | Built | Proves |
|---|---|---|
| 14 | Module 2 closed: the e2e tests and the load-test report back (a clean-up had removed them), and a 1,000-request check that every 302 has one click row | AC3, AC9, AC13 |
| 15 | RabbitMQ and Kafka, locally and in Docker; the queues and topics declared in code; the event envelope with a ULID id; `processed_events`; `/health` shows both | |
| 16 | clicks through Kafka: the API's buffer, the batch writer, `clicks.event_id` unique. The Redis click queue went | AC14, AC15, AC16 |
| 17 | emails through RabbitMQ: the email worker, priority, retries, the dead-letter queue, the Email log with Retry | AC20, AC21 |
| 18 | `Idempotency-Key` on `POST /links` | AC23 |
| 19 | delayed jobs: the 30-day Trash erase, and share-expiring and invite-expiring reminders | AC22 |
| 20 | the outbox and its relay, in-app notifications and their settings, the audit log | AC19 |
| 21 | reports: `202` at once, built by the worker as PDF or CSV, retries, a 7-day download | AC17, AC18 |
| 22 | the admin's System health page: queues, Kafka lag, dead letters, heartbeats | |
| 23 | the Module 4 lab: the load run again on all three builds, and the failure drills | AC24 |

The drills found three bugs, each fixed with a test: the worker's consumers didn't come back after RabbitMQ did;
an API process could lose every click after Kafka restarted; and Retry could show a delivered email as queued.

## Phases 24 to 26 (23 Dec)

- **24, housekeeping:** `routes/`, `services/` and `tests/` were split into subfolders by area (auth, org, links,
  notify, admin, messaging, lab). Old notes may name files at their old place, like `tests/test_links.py`.
- **25, the click fixes:** Kafka counts as down only after an error or 3 slow sends in a row; each API process keeps
  up to 20,000 clicks instead of 1,000; and resending the buffer no longer makes redirects wait on a Kafka that's
  still down.
- **26, proving it:** the full load again (0 of 1,945,601 clicks lost), the Kafka outage drill (0 lost, p95 5.5 ms)
  and the overflow drill (with the old 1,000-click buffer, every lost click counted and logged).

After that, the owner added the README's high-level design, its icons, and the licence.

## Phases 27 to 33: the docs (from 24 Dec)

- **27:** local notes moved to `doc/`, which is never committed; `docs/agent/`, `docs/agent/guardrails/` and
  `docs/human/` created.
- **28:** the agent docs about the system: [`overview.md`](overview.md), [`architecture.md`](architecture.md),
  [`codebase.md`](codebase.md), [`working-rules.md`](working-rules.md).
- **29:** data and contracts: [`database.md`](database.md), [`migrations.md`](migrations.md),
  [`messaging.md`](messaging.md), [`redis.md`](redis.md), [`api.md`](api.md), [`config.md`](config.md).
- **30:** behaviour and history: security, the frontend, XYZ, the worker, testing, the load lab, this page,
  [`decisions.md`](decisions.md), [`known-limits.md`](known-limits.md), [`playbooks.md`](playbooks.md).
- **31:** the guardrails: 38 rules in five pages, each tied to the code that enforces it and the test that
  catches it ([`guardrails/README.md`](guardrails/README.md)).
- **32:** the human docs: [`../human/`](../human/README.md), eight short pages written from these, each checked
  against the code again.
- **33:** a final check before the docs were committed: every link, path and diagram (28) checked again, a privacy
  scan for secrets and personal details, and the backend tests run.

## Old names you may meet

| In old code or notes | Today |
|---|---|
| `maintainer`, `user` (roles) | `coordinator`, `member` |
| `username`, `personal_email`, `company_email` | one `email`, on the company's domain |
| `queue_id`, a Redis click queue or Stream | `event_id`, clicks through Kafka |
| a fixed one-minute window | a sliding window |
| `tests/test_<name>.py` | `tests/<area>/test_<name>.py` |
