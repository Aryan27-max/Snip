# How Snip grew

Snip was built in small steps, from a product requirements document (the PRD), between 11 and 23 December 2026.
The steps are still visible: in the 46 commits, in the 21 database migrations (kept as they were written, on
purpose), and in the `Phase N` notes at the top of many files. This page puts the whole story on one page. The
long version is [`../agent/history.md`](../agent/history.md).

```mermaid
flowchart LR
    a["A sign-in service<br/>11 to 14 Dec"] --> b["Module 2: the product<br/>Phases 0 to 13"]
    b --> c["Module 4: message queues<br/>Phases 14 to 23"]
    c --> d["Fixes and re-runs<br/>Phases 24 to 26"]
    d --> e["These docs<br/>Phases 27 to 33"]
```

| When (2026) | Phases | What came | Migrations |
|---|---|---|---|
| 11–14 Dec | before the phases | A sign-in service: passwords and emailed codes, reset links, Google, Login with Snip, Snip Cloud, the web app, XYZ | `0001`–`0005` |
| 14–16 Dec | 0–13 | The link shortener: roles, sessions, the admin console, rate limits, row-level security, workspaces, links, the redirect, sharing and stats, QR codes, the first load test, Docker | `0006`–`0015` |
| 22 Dec | 14–23 | Kafka for clicks; RabbitMQ for emails, notices, reports and delayed jobs; the outbox; the worker; System health; failure drills | `0016`–`0021` |
| 23 Dec | 24–26 | Folders by area, the click fixes, and the load runs again | none |
| from 24 Dec | 27–33 | These docs | none |

## The modules

The PRD is split into modules, and its acceptance criteria (AC1 to AC24) say how each is proved.

- **Module 2: the product.** Companies, roles, sign-in, workspaces, links, the redirect, sharing, stats and QR
  codes. AC1 to AC13.
- **Module 3: Redis.** A cache for short links and a rate limiter. It has no acceptance criteria of its own, but
  Snip has both, and they're what make the redirect fast.
- **Module 4: message queues.** Clicks, emails, notices, reports and delayed work taken off the request path, so a
  slow or broken part never slows a visitor down. AC14 to AC24.

All 24 criteria pass, each proved by a test or a load-test report ([`../agent/overview.md`](../agent/overview.md)
lists them).

## Before the phases: a sign-in service

The project began as a FastAPI and Postgres sign-in service, and Snip was built on top of it. A company signed up,
its admin invited people by link, and everyone signed in with a password and then an emailed code. It already had
Sign in with Google, and Snip as a sign-in provider for other apps: Login with Snip, Snip Cloud and the example app
XYZ. People then had a username, a personal email and a company email; one work email replaced all three later.

## Module 2, Phases 0 to 13

| Phase | What was built | Proves |
|---|---|---|
| 0 | `/health` | |
| 1 | The four roles (Admin, Coordinator, Member, Viewer) and the permission table | |
| 2 | One work email per person, on the company's domain; signing up | AC1 |
| 3 | Server-side sessions, the CSRF check, one live code per purpose, stronger passwords | AC2 |
| 4 | The admin console's Users page: invite, resend, disable, reset | AC3, AC4 |
| 5 | Rate limits, in Redis or Postgres | AC10 |
| 6 | Row-level security: the `snip_app` account, and a rule on every table with company data | AC5, AC6 |
| 7 | Workspaces and their people | |
| 8 | Links, with their history | AC5 |
| 9 | The public redirect, in the PRD's way (every click to Postgres) and the fast way (Redis and a queue) | AC8, AC9, AC11 |
| 10 | Sharing one link with a Viewer, click stats and CSV, click-limit alerts | AC7 |
| 11 | QR codes and "Test the redirect" | AC12 |
| 12 | The first load test: five runs and a report | AC13 |
| 13 | Docker (secrets made on first start, nothing running as root, ports on your machine only) and the browser tests | |

**What the first load test found.** Under heavy load, rate-limit checks timed out and let visitors through
unchecked, and the fixed one-minute window let twice the limit through around each minute's end. So skipped checks
are now counted and shown on `/health`, Redis got a bigger connection pool that waits instead of failing, and the
limit became a sliding window.

## Module 4, Phases 14 to 23

| Phase | What was built | Proves |
|---|---|---|
| 14 | Module 2 closed off: the browser tests and the load report back, and a check that every redirect saves exactly one click | AC3, AC9, AC13 |
| 15 | RabbitMQ and Kafka, set up in code; one shape for every message; the "done once" table | |
| 16 | Clicks through Kafka: the API's buffer, the batch writer, one id per click | AC14, AC15, AC16 |
| 17 | Emails through RabbitMQ: priorities, retries, the dead-letter queue, the Email log with Retry | AC20, AC21 |
| 18 | `Idempotency-Key` for making links | AC23 |
| 19 | Delayed jobs: the 30-day Trash erase, and reminders before shares and invites end | AC22 |
| 20 | The outbox, in-app notifications and their settings, the audit log | AC19 |
| 21 | Reports built in the background, as PDF or CSV | AC17, AC18 |
| 22 | The System health page | |
| 23 | The failure drills: Postgres, RabbitMQ or Kafka switched off, a full click buffer, a writer killed mid-batch, a code during a 500-email blast, the mail server down | AC24 |

**What the drills found:** three bugs, each fixed with a test. The worker's consumers didn't come back after
RabbitMQ did; an API process could lose its clicks after Kafka restarted; and Retry could show a delivered email as
still queued.

## Phases 24 to 26

- **24:** the code was sorted into folders by area: auth, org, links, notify, admin, messaging.
- **25:** the click fixes. Kafka counts as down only after an error or 3 slow sends in a row, each API process
  holds up to 20,000 waiting clicks instead of 1,000, and resending them no longer slows redirects down.
- **26:** the load test again, with 1,000 users for 5 minutes: 6,530 requests a second, p95 221 ms, and 0 of
  1,945,601 clicks lost.

## The 22 migrations

Each migration changes the database one step. They are never edited or squashed, so this list is also the
database's history.

| Migration | What it added |
|---|---|
| `0001` | Companies, roles, users, emailed codes and invite links: the sign-in service |
| `0002` | Sign in with Google |
| `0003` | Snip Cloud and Login with Snip: projects, their addresses, their people, one-time codes |
| `0004` | The "Allow" screen shows once |
| `0005` | An ID token carries only what the app asked for |
| `0006` | The PRD's role names: `maintainer` became `coordinator`, `user` became `member` |
| `0007` | One work email per person, instead of a username and two emails |
| `0008` | Server-side sessions; one live code per purpose |
| `0009` | Disabling people; invite and reset links kept after use |
| `0010` | Rate-limit counters in Postgres |
| `0011` | Row-level security: `snip_app`, and `company_id` on every company table |
| `0012` | Workspaces and their members |
| `0013` | Links and their history |
| `0014` | Clicks |
| `0015` | Sharing a link with a Viewer; click-limit alerts |
| `0016` | "Done once": which messages each consumer has handled |
| `0017` | Every click's own id, as clicks moved to Kafka |
| `0018` | The Email log |
| `0019` | Idempotency keys |
| `0020` | The outbox, notifications and their settings, the audit log |
| `0021` | Reports and weekly schedules |
| `0022` | An index behind every foreign key, so deletes never scan a whole table |

## Old names you may meet

| In old code or notes | Today |
|---|---|
| `maintainer`, `user` (roles) | `coordinator`, `member` |
| `username`, `personal_email`, `company_email` | one `email`, on the company's domain |
| a Redis click queue, `queue_id` | clicks through Kafka, `event_id` |
| a fixed one-minute window | a sliding window |
| `tests/test_<name>.py` | `tests/<area>/test_<name>.py` |
