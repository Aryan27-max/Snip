# Playbooks

_Checked against commit `121692a` on 2026-12-24._

Step-by-step recipes for the changes this project sees most. Each one is short and points to the page with the
details. Never break a rule in [`guardrails/`](guardrails/README.md) on the way.

## Every change

1. **Find the code first:** `graphify query "<what you're changing>"`, then read only the files it points to.
2. **Keep the layers:** `middleware/` → `routes/<area>/` → `services/<area>/` → `database/`. A route checks who's
   asking and turns errors into answers; the work is in a service ([`architecture.md`](architecture.md)).
3. **Write the tests with the change** ([`testing.md`](testing.md)), then run them, after checking that no
   load-lab drill is running.
4. **After code changes:** `graphify update .`.
5. **Update the matching page in `docs/agent/`** in the same change, and its "checked against" line.
6. **Commit only when the owner asks**, staging files by name ([`working-rules.md`](working-rules.md)).

## Add a route

1. Put it in its area's file in `routes/<area>/` ([`codebase.md`](codebase.md)), guarded with
   `Depends(require(Action.X))`, or `Depends(get_current_user)` if any signed-in person may call it.
2. Use the house error style and a new `UPPER_SNAKE` code for each new case.
3. A new router goes into `main.py` before `redirects.router`, and a new top-level path word into `RESERVED` in
   `services/links/links.py`.
4. A route that makes something a client might send twice takes `Idempotency-Key`.
5. Tests, the web app's calls, and [`api.md`](api.md) ("Changing the API" has the details).

## Add a permission

1. Add the `Action` and its row in `MATRIX` in `middleware/permissions.py`, and the same row in
   `frontend/src/lib/permissions.ts`. `tests/org/test_roles.py` fails if the two differ.
2. Guard the route with `Depends(require(Action.X))`; in the web app, use `can(role, "x")` or
   `rolesFor("x")`.
3. Make sure a route really checks it: six actions in the table today are checked by the workspace role instead
   ([`known-limits.md`](known-limits.md)).

## Add a table or a column

1. Back up the development database, then write a new migration: never edit an old one
   ([`migrations.md`](migrations.md), "Adding a migration, step by step").
2. A table with company data gets `company_id`, a pair foreign key to its parent, forced row-level security with
   policies, and only the grants `snip_app` needs. Then add it to `TENANT_TABLES` in
   `tests/org/test_row_level_security.py`.
3. Update `database/models.py`, try the migration up, down and up on a throwaway database, and run the tests.
4. Rows that expire get a line in `services/cleanup.py` ([`worker.md`](worker.md)).
5. Update [`database.md`](database.md) and [`migrations.md`](migrations.md).

## Add an event, a consumer, a delayed job or a Kafka topic

- **An event:** `outbox.emit()` inside the change's transaction, before its commit. The audit log gets it with no
  work; bind a queue only for a consumer that must act on it.
- **A consumer:** a `WorkQueue` in `rabbit.QUEUES`, a work function run through `rabbit.consume()` with its own
  consumer name (its name in `processed_events`), and a line in `CONSUMERS` in `worker.py`.
- **A delayed job:** a message through `snip.delay` that carries what must still be true when it arrives; the
  worker checks it. Never a cron job.
- **A topic:** add it to `kafka.TOPICS`; it's created at start.
- Changing a queue's arguments needs a new queue name ([`messaging.md`](messaging.md), "Changing it").

## Add a worker job

1. Write the job as an `async` function with no arguments, in its area's service.
2. Add `Job("name", every_seconds, function)` to `JOBS` in `worker.py`. A failure is logged and the job tries
   again after its pause, at least `FAILED_PAUSE_SECONDS` (5); the worker keeps running.
3. Make it safe with several workers: claim rows with `FOR UPDATE SKIP LOCKED`, or take a Redis lock with
   `SET NX` and an expiry, as the System health job does.
4. Tests, and the jobs table in [`worker.md`](worker.md).

## Add an email

1. A template file in `templates/` and a render function in `services/notify/mailer.py` that returns the subject,
   the HTML and the text.
2. Add its `Kind` to `KINDS`, with a priority: 9 for security mail (codes, resets), 5 for the rest, 1 for bulk.
3. Send it with `queue_email()`, never with SMTP from a route: codes and links go in the sealed
   values, so they're never readable in RabbitMQ or `email_log`.
4. Tests in `tests/notify/test_emails.py` ([`messaging.md`](messaging.md), "Emails").

## Add a page to the web app

1. `frontend/src/app/<path>/page.tsx`, a client component guarded with `useSession(...)` (`adminOnly`, or
   `roles: rolesFor(action)`) and wrapped in `AppShell`.
2. Call the API with `api()` from `src/lib/api.ts`; it adds the CSRF header and turns errors into `ApiError`.
3. Add the menu item in `AppShell.tsx`, behind `can(...)`.
4. A new top-level path word goes into the backend's `RESERVED` list too.
5. An e2e test if it's a main flow; [`frontend.md`](frontend.md) ("Changing it").

## Add a setting

1. `config.py`, with a default and a comment that says why.
2. `.env.example`, with a placeholder, never a real value.
3. `tests/conftest.py` if the tests need another value; `docker-compose.yml` if Docker does.
4. [`config.md`](config.md).

## Add a rate limit

1. A `Rule(prefix, limit, window, fail_open=…)` in `services/rate_limit.py`. Decide `fail_open` first: let through
   when the counter store is down (public pages that must keep working) or refuse (anything that guards sign-in).
2. Check it where it applies; several keys checked together cost one round trip.
3. Tests in `tests/test_rate_limits.py`, which run on both backends, and the key list in [`redis.md`](redis.md).

## Add a Redis key

Give it an expiry (today only three of System health's keys have none), never keep data that exists only in Redis, and
list it in [`redis.md`](redis.md). Remember that key names are readable: no secrets in them.
