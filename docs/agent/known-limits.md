# Known limits

_Checked against commit `121692a` on 2026-12-24._

What Snip doesn't do, where it can still lose something, and where the code and its notes disagree. Each one is
known and left on purpose or for later. If you fix one, delete it here in the same change; if you find a new one,
add it.

## Where data can still be lost

- **The click buffer is in memory.** Each API process keeps the clicks Kafka can't take yet (up to
  `CLICK_BUFFER_SIZE`, 20,000). If the process crashes or is killed, what it holds is gone. A Kafka outage longer
  than about 12 s at full load fills it, and further clicks are counted and logged as lost, never silently.
  Writing the overflow to a local file would close this, at the cost of more code ([`load-lab.md`](load-lab.md)).
- **One Kafka node, no copies.** Locally and in Docker, Kafka runs as one node with a replication factor of 1. If
  its disk is lost, clicks not yet saved go with it.
- **A quick repeat visit may not be counted.** A short link's 302 says `Cache-Control: private, max-age=90`, so
  the visitor's own browser may reuse it for up to 90 seconds without asking Snip. A second visit in that time
  isn't counted, and that browser may follow an edited link's old destination for up to 90 seconds. Other
  visitors get the new one at once. A 301 would be far worse: browsers keep it forever.
- **The link cache can be stale.** If Redis misses `forget()` after a change, the old destination can be served for
  up to 300 s, until its key expires ([`redis.md`](redis.md)).

## Under load

- **Rate limits can be skipped.** A redirect's limit check gets `RATE_LIMIT_TIMEOUT_MS`; when the counter store doesn't
  answer in time, the redirect goes through (counted on `/health`). In the lab's Postgres mode (`MODE=postgres`), 72% of
  checks were skipped at 1,000 users, because the API's CPU was full. Only the Redis limiter fixes that, not a code
  change.
- **The sliding window is an estimate:** it assumes last minute's requests were spread evenly.
- **System health answers 500 while Redis is down.** It reads its samples from Redis, and Redis's errors aren't the
  ones `middleware/errors.py` turns into a 503.

## Security and privacy

- **One-time tokens reach the API's access log.** uvicorn's access log is on by default (the dev command and the
  Docker image) and writes each request's full address, query string included. The web app's set-password page
  checks its link with `GET /auth/link?purpose=…&token=…`, and the API's older `GET /auth/reset-password?token=…`
  page takes it the same way, so every invite or reset link that's opened leaves its token in the log. An unused
  invite token sets a password for a new account; a reset token, for an existing one. Until the token travels in
  a request body instead, treat the API's logs as secret or run uvicorn with `--no-access-log`
  ([`guardrails/security.md`](guardrails/security.md), S1).
- **Behind a proxy only.** The API trusts `X-Forwarded-For` from `TRUSTED_PROXIES`, and Next.js doesn't append to
  it. Exposed directly, a visitor could get around the per-IP limits. Production needs a proxy that appends the
  real address ([`security.md`](security.md)).
- **Redis key names hold work emails and IPs** (the rate-limit counters `rl:email:…`, `rl:auth-ip:…`, `rl:ip:…`),
  for up to 31 minutes. Don't print or share Redis dumps.
- **An email message shows its recipient.** The codes and links in it are sealed, but the template name, the
  address and the person's id are readable in RabbitMQ.
- **The breached-password check is off** by default (`PWNED_PASSWORDS_CHECK`). Turned on, it sends the first 5
  characters of the password's SHA-1 to the Pwned Passwords service.
- **No "change password" while signed in.** A password changes only through "forgot password" (an emailed code) or
  an admin's reset link.
- **Login with Snip is sign-in only:** the token endpoint returns an ID token, nothing else. No access or refresh
  tokens, no userinfo or logout endpoint; the client secret goes in the POST body only.
- **One signing key at a time.** Deleting `keys/snip_signing_key.pem` rotates it, and every ID token signed with
  the old key stops verifying at once. They last 10 minutes, so few are affected.
- **Changing `JWT_SECRET` breaks things that were made with it:** CSRF values, sealed emails still in a queue,
  waiting codes, a Google sign-in under way, click IP hashes ([`config.md`](config.md), "What `JWT_SECRET` protects").

## Code and notes that disagree

- **Six permission actions no route checks:** `edit_any_link`, `edit_own_link`, `share_any_link`,
  `restore_any_link`, `restore_own_link` and `manage_workspace_people` are in the permission table
  (`middleware/permissions.py`) and its copy in `frontend/src/lib/permissions.ts`, but the API decides these by the
  person's role in the workspace instead (`may_change()` and `may_share()` in `routes/links/links.py`; the
  workspace routes for its people). The web app uses `edit_any_link` only to choose what to show. Today both say
  the same, but changing the table alone changes nothing.
- **14 settings missing from `.env.example`:** `SMTP_TIMEOUT_SECONDS`, `KAFKA_TOPIC_PREFIX`,
  `BROKER_TIMEOUT_SECONDS`, `KAFKA_SEND_TIMEOUT_MS`, `CLICK_BUFFER_SIZE`, `KAFKA_SLOW_SENDS_IN_A_ROW`,
  `KAFKA_RETRY_SECONDS`, `CLICK_BATCH`, `PROCESSED_EVENTS_DAYS`, `EMAIL_PREFETCH`, `RABBIT_RETRY_SECONDS`,
  `IDEMPOTENCY_HOURS`, `GOOGLE_DISCOVERY_URL`, `GOOGLE_LOGIN_MINUTES`. Each has a default in `config.py`, and
  [`config.md`](config.md) lists them all.
- **Stale comments:** `routes/auth/google_auth.py` (its docstring) says Google matches a person's "personal
  email"; since migration `0007` it's the work email. `services/notify/email_worker.py` says `email.send` is also
  bound to business events "for later phases"; those bindings are now removed at start (`OLD_BINDINGS` in
  `services/messaging/rabbit.py`). `middleware/logs.py`'s example line and a comment in `frontend/src/lib/api.ts`
  name the error `WRONG_PASSWORD`; a wrong password now answers `INVALID_CREDENTIALS`.
- **A start-up warning promises too much:** when RabbitMQ or Kafka can't be set up, the log says "/health will
  show it". `/health` only checks that each broker answers, so a queue RabbitMQ refuses to declare (one whose
  settings changed) shows only in the log ([`guardrails/messaging.md`](guardrails/messaging.md), M5).

## Running it

- **The tests and the load lab share the RabbitMQ vhost `snip_test`:** never run both at once
  ([`testing.md`](testing.md)).
- **Each e2e run leaves a company behind,** on a made-up domain. Delete it afterwards.
- **Git ignores every `*.md` file** except `README.md`, `/AGENTS.md` and `docs/**/*.md`. A new Markdown file
  elsewhere (`frontend/AGENTS.md`, for example) isn't committed.
- **These pages can drift.** Each says which commit it was checked against; counts and lists in them come from the
  code at that commit.
- **macOS refuses some connections** in the first second of a load run with 500 users or more: its listen queue
  holds 128. That's the laptop, not Snip.
