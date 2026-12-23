# Guardrails

_Checked against commit `121692a` on 2026-12-24._

What must never be broken. Each line below is one rule; its card says why it exists, what breaks, the safe way to
change it, and the test that catches it. If a task seems to need breaking one, stop and ask the owner. If the owner
agrees, change the code, the test and the card together.

| Page | Covers |
|---|---|
| [`database.md`](database.md) | Migrations, row-level security, the app's database user, the audit log, which database to touch |
| [`security.md`](security.md) | Secrets, hashing, sessions and CSRF, admins' second step, Login with Snip, private addresses, proxies |
| [`messaging.md`](messaging.md) | The click pipeline, the outbox, doing each message's work once, queue settings, priorities, delayed jobs |
| [`api-contracts.md`](api-contracts.md) | Shapes the web app and the apps depend on, route order, redirects, caching, the permission table |
| [`environment.md`](environment.md) | Test isolation, the load lab, the owner's services, ports |

## Never

**The database** ([`database.md`](database.md))

- **D1** Edit, rename, delete or squash a migration.
- **D2** Add a table with company data without `company_id` and forced row-level security.
- **D3** Connect the app as the owner, or give `snip_app` more rights.
- **D4** Change or delete a row of the audit log.
- **D5** Point the tests or the load lab at the development database.
- **D6** Change the schema by hand.

**Security** ([`security.md`](security.md))

- **S1** Put a secret in git, in a log or in chat.
- **S2** Store a password, token, code or client secret as it is, instead of its hash.
- **S3** Rename or loosen the session cookie, the CSRF cookie or the CSRF header.
- **S4** Let an admin sign in with one step.
- **S5** Answer differently for an unknown account, or let sign-in through when its limit can't be counted.
- **S6** Remove or loosen a check in Login with Snip.
- **S7** Change the issuer or the signing key without updating every app.
- **S8** Change `JWT_SECRET` without meaning to.
- **S9** Let Snip's server open a private address.
- **S10** Believe `X-Forwarded-For` or the country header from anyone but Snip's own proxy.

**Messaging** ([`messaging.md`](messaging.md))

- **M1** Tell Kafka a batch is done before Postgres has saved it.
- **M2** Give a click a new id on its way to Postgres.
- **M3** Publish an event outside its change's transaction.
- **M4** Do a message's work without a done-once guard.
- **M5** Change an existing queue's settings in place.
- **M6** Lose a message, a click or an email without a trace.
- **M7** Put a secret in a message.
- **M8** Let a sign-in code wait behind bulk mail.
- **M9** Run a delayed job without checking that it should still run.
- **M10** Let a broker create topics or queues by itself.

**API contracts** ([`api-contracts.md`](api-contracts.md))

- **A1** Change the error shape, or rename an error code.
- **A2** Rename or remove a field the web app or an app reads.
- **A3** Register a route after the redirect, or leave a new top-level path out of `RESERVED`.
- **A4** Answer a short link with 301.
- **A5** Let an answer be cached without meaning to.
- **A6** Change one permission table without the other.
- **A7** Drop `Idempotency-Key` from making a link or a report.

**The environment** ([`environment.md`](environment.md))

- **E1** Run the backend tests while a load-lab drill runs.
- **E2** Point a test at the app's or the lab's data.
- **E3** Run a load-lab command without `loadtest/env.py`.
- **E4** Stop the owner's services.
- **E5** Take a port another program owns.

## How you work

Git, commits, backups and tests have their own rules in [`../working-rules.md`](../working-rules.md): commit only
when the owner asks, never push, no AI co-author lines, stage files by name.

## Rules no test can catch

D1 (an edited migration), D5 (the Postgres side), S1 (the logs), S8, M5, E1 and E5 have no test. Their cards say
what to check by hand, and a review should look for them.

## Known gaps

- **S1:** the one-time tokens of invite and reset links reach uvicorn's access log, because the web app checks a
  link with `GET /auth/link?…&token=…` ([`security.md`](security.md), S1; [`../known-limits.md`](../known-limits.md)).
- **A6:** six actions in the permission table are decided by the workspace role instead
  ([`../known-limits.md`](../known-limits.md)).
