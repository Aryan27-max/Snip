# Messaging

_Checked against commit `121692a` on 2026-12-23: the exchanges, queues, bindings and topic below were also read from
the running brokers (34 queues, 25 bindings, 3 exchanges, 1 topic)._

Snip uses two brokers:

- **Kafka** carries the clicks: many small events a second, kept in order per link, and kept for 7 days whether
  they've been read or not, so they can be replayed. (The PRD put clicks on a RabbitMQ queue; Kafka was our choice.)
- **RabbitMQ** carries all other work a person shouldn't wait for: emails, in-app notices, the audit log, reports
  and delayed jobs.

Everything on both brokers is declared in code when the API or the worker starts (`services/messaging/brokers.py`,
`prepare()`), never by hand. Declaring again changes nothing. A broker that's down at start isn't fatal: the API
keeps serving, `/health` shows it, and a restart declares everything once the broker is back.

## Where they run

| | Development | Tests |
|---|---|---|
| RabbitMQ | the vhost in `RABBITMQ_URL`, normally `snip` | the vhost `snip_test`, on the same server; the load lab uses it too, so never run both at once |
| Kafka | `KAFKA_BOOTSTRAP_SERVERS`; topic `clicks` (`KAFKA_TOPIC_PREFIX` is empty) | the same broker; topic `snip-test-clicks` (prefix `snip-test-`) |

The settings: [`config.md`](config.md). The local Kafka has `auto.create.topics.enable=false` (README's set-up), so
a misspelt topic name fails loudly instead of making a new topic.

## The whole picture

```mermaid
flowchart TB
    REQ["a request:<br/>change + outbox row,<br/>one transaction"] --> OB[("outbox table")]
    OB -->|"worker relay, every 0.5 s"| EV{{"snip.events<br/>topic exchange"}}
    OB -->|"trash.erase, reminders"| DL{{"snip.delay<br/>direct exchange"}}
    API["the API: sign-in codes,<br/>invite and reset links"] --> ES["email.send"]
    EV --> AU["audit.write"]
    EV --> NI["notify.inapp"]
    EV --> RB["reports.build"]
    NI -->|"emails people chose"| ES
    DL --> TW["trash.erase.wait"] --> TE["trash.erase"]
    DL --> LW["later.wait.1d … 1s"] --> LD["later.due"]
    LD -.->|"when due and still true:<br/>a new event"| EV
    RED["the redirect"] --> K[("Kafka topic clicks")] --> CW["click writer"] --> PG[("clicks table")]
```

## The envelope: one shape for every message

Every message on both brokers is the same JSON (`services/messaging/events.py`, `Event`):

| Field | What it is |
|---|---|
| `event_id` | a ULID: 26 characters, unique, sorts by time. Made once by the sender; every copy and retry keeps it |
| `type` | what happened, lowercase words joined by dots: `link.shared`, `click.recorded` |
| `company_id` | whose event it is: the consumer works inside this company (row-level security) |
| `occurred_at` | when, with a time zone; stored as UTC |
| `payload` | the details; what goes in depends on the type |

Unknown fields are refused, and a message that doesn't parse is a `BadEvent`: retrying can't fix it, so it goes
straight to the dead-letter queue.

On RabbitMQ each message is also persistent (written to disk), `content_type` is `application/json`, and
`message_id`, `type` and `timestamp` repeat the envelope's. The headers Snip sets:

| Header | Set when |
|---|---|
| `x-attempt` | a failed message is copied to a retry queue (1, 2, 3) or to the `.dlq` |
| `x-last-error` | on the copy in a retry queue: the error, at most 500 characters |
| `x-failure-reason` | on the copy in a `.dlq`: why it failed for good (FR-MQ7) |
| `x-retried` | an admin moved it out of the `.dlq` again (counts up) |

RabbitMQ's own `x-death` header is dropped from every copy.

## Kafka: the clicks

| Topic | Partitions | Key | Kept | Copies | Read by |
|---|---|---|---|---|---|
| `clicks` | 3 | the link id, so one link's clicks stay in order | 7 days | 1 (one broker) | the click writer, group `click-writer` |

Code: `services/messaging/kafka.py` (topic, producer, "is Kafka down?", lag) and `services/links/clicks.py` (the
click, the buffer and the writer). In `REDIRECT_MODE=postgres` the redirect saves each click itself and the topic
stays empty; in `redis` mode (the default) clicks go through Kafka:

1. **The redirect** makes a `click.recorded` event and sends it with `acks="all"` and idempotence on (Kafka confirms
   only once it's written, and a resend can't store it twice). It waits at most `KAFKA_SEND_TIMEOUT_MS` (200), then
   answers the visitor. It never waits for Postgres (FR-MQ3).
2. **If Kafka is slow or down,** the click goes into the API process's buffer (`CLICK_BUFFER_SIZE`, 20,000), which
   is sent again every second. Kafka counts as down after an error, or after `KAFKA_SLOW_SENDS_IN_A_ROW` (3) slow
   sends in a row; while it's down, redirects skip it for `KAFKA_RETRY_SECONDS` (5) and only the buffer's resend
   tries it. A full buffer drops the click and counts it in `clicks_lost` on `/health`; the visitor still gets the
   redirect (FR-MQ4, FR-R6).
3. **After a broker restart** the producer can be refused for good (its batch numbering is broken). Those errors
   (`kafka.BROKEN`) replace the producer with a new one; the clicks it held are in the buffer.
4. **The click writer** (the worker's "save clicks" job) reads up to `CLICK_BATCH` (200) clicks, saves them with one
   `INSERT … ON CONFLICT (event_id) DO NOTHING` per company, commits, and only then commits its Kafka offsets. If
   it dies in between, the next run reads the same clicks again and saves nothing twice (AC15, FR-MQ5).
5. **Bad messages** (not a click, bad fields) are logged and skipped, and a row Postgres refuses is dropped on its
   own, so one broken message can't block the topic. Clicks for a link erased since are skipped.

A new consumer group starts at the oldest click (`auto_offset_reset="earliest"`). Several workers can run: Kafka
gives each its own partitions. How far the writer is behind is `click_queue` on `/health`.

## RabbitMQ

Code: `services/messaging/rabbit.py`. Every queue is durable and of the classic type (one node; priorities need it).

### Exchanges

| Exchange | Kind | What goes there |
|---|---|---|
| `snip.events` | topic | business events; the routing key is the event's type. Who listens is not the sender's business (FR-N4) |
| `snip.delay` | direct | messages that must wait before a worker sees them |
| `snip.dlx` | direct | dead letters; the routing key is `<queue>.dlq` |
| the default exchange (`""`) | direct | straight to one queue by its name: `email.send`, and every retry and `.dlq` copy |

### Work queues

Each has `x-dead-letter-exchange = snip.dlx`, so a message RabbitMQ itself rejects ends in the same `.dlq`.

| Queue | Fed by | Retries after | Prefetch | Consumer (its `processed_events` name) |
|---|---|---|---|---|
| `email.send` | the default exchange; priorities 0–10 (`x-max-priority` 10) | 10 s, 1 min, 10 min | `EMAIL_PREFETCH` (1) | `services/notify/email_worker.py` (`email`) |
| `notify.inapp` | `snip.events`: `#.shared`, `share.expiring`, `link.updated`, `link.deleted`, `link.spike`, `user.disabled`, `invite.expiring`, `report.ready`, `report.failed`, `system.warning` | 5 s, 30 s, 2 min | 10 | `services/notify/notifications.py` (`notify`) |
| `audit.write` | `snip.events`: `#` (every event) | 5 s, 30 s, 2 min | 10 | `services/admin/audit.py` (`audit`) |
| `reports.build` | `snip.events`: `report.requested` | 30 s, 2 min, 10 min | 1 | `services/admin/reports.py` (`reports`) |
| `trash.erase` | `trash.erase.wait`, when its wait ends | 1 min, 10 min, 1 h | 10 | `services/messaging/delayed.py` (`trash.erase`) |
| `later.due` | the `later.wait.*` steps, when theirs ends | none: see "Waiting" | 20 | `services/messaging/delayed.py` (none: it only sends the reminder on) |

The worker runs all six consumers (`worker.py`, `CONSUMERS`) and starts one again 5 s after it fails.

### Retry and dead-letter queues

- **A retry step** is a queue with a fixed time-to-live and no consumer, named `<queue>.retry.<wait>`:
  `email.send.retry.10s`, `.1m`, `.10m` and so on (15 in all). A failed message is copied there; when its time is up
  RabbitMQ hands it back to the work queue (`x-dead-letter-exchange` is the default exchange, routing key the work
  queue's name).
- **A dead-letter queue** `<queue>.dlq` (6 in all) holds what failed for good, bound to `snip.dlx`. Nothing reads
  them: they wait for a person. System health warns about any message in one.

### Waiting: `snip.delay`

RabbitMQ expires only the message at the front of a queue, so one queue must only hold messages that all wait the
same time.

| Queue | Bound with key | Waits | Then to |
|---|---|---|---|
| `trash.erase.wait` | `trash.erase` | each message's own expiry: always `TRASH_ERASE_SECONDS` (30 days) | `trash.erase` |
| `later.wait.1d`, `.1h`, `.10m`, `.1m`, `.10s`, `.1s` | `later.1d` … `later.1s` | a fixed 1 day … 1 second | `later.due` |

A reminder hops the ladder: it waits on the longest step that doesn't go past its due time (2 days 3 hours left:
1 d, 1 d, 1 h, 1 h, 1 h), and `later.due`'s consumer sends it on to the next step until it's due. When due, it
checks the reminder is still true (the share still ends then; the invite is still open) and publishes it to
`snip.events`, or drops it. A check that fails is tried again a minute later, 10 tries at most, then goes to
`later.due.dlq`. Nothing is ever cancelled: each delayed message carries what was true when it was sent, and does
nothing if that changed (code: `services/messaging/delayed.py`).

### One delivery, start to end

`rabbit.handle()`, for every consumer except `later.due`:

1. Parse the envelope. Broken → copy to the `.dlq` with `x-failure-reason`.
2. Do the work inside `handle_once` (below). Done, or already done → ack.
3. It failed: copy it to the next retry step with `x-attempt` + 1. Past the last step, or the error is `Permanent`
   (retrying can't help, e.g. a mail server's 550) → copy it to the `.dlq` with the reason.
4. Ack the original only after RabbitMQ confirms the copy, so a message is never lost in between. If even the copy
   fails, the original is put back (`nack`, requeue).
5. Tell the consumer's `on_failure` (the email log and reports use it to record the attempt).

### Taking messages out of a `.dlq`

`rabbit.retry_dead()` moves chosen messages back into their work queue, same body and `event_id`, with
`x-attempt` reset. It reads the `.dlq` without acking; a message it doesn't want goes back when its channel closes.
At worst a message is in both places, and `processed_events` still does the work once. Today the Email log uses
it: `POST /admin/emails/{email_id}/retry` and `POST /admin/emails/retry-failed`. A failed report isn't moved: its
page's Try again asks for a new report.

## Every message type

Business events carry `actor_id` (who did it; empty when Snip itself did), `actor_name` and `target`
(`link:12`, `user:7`, `report:3`, `share:5`, `queue:<name>`). The audit log keeps those two in their own columns
and the rest of the payload as `details`. Events about a person add `user_id` and `user_name`
(`outbox.user_event`). Events about a link add `link_id`, `code`, `label`, `owner_id`, `workspace_id`, `action` and
`detail` (`record()` in `routes/links/links.py`).

**Never put a code, a link or a password in an event:** every event reaches the audit log.

| Type | Made by | Travels | Payload, besides the fields above | Heard by |
|---|---|---|---|---|
| `user.invited` | `routes/org/invites.py`; `routes/org/users.py` (resend, invite again) | outbox → `snip.events` | `role`, `expires_hours`, `how` (`invite`, `resend`, `again`); `resends_today` on a resend | audit |
| `user.invite_revoked` | `routes/org/users.py` | same | none | audit |
| `user.disabled` | `routes/org/users.py` | same | `role`, `reason` | notify (the company's coordinators), audit |
| `user.enabled` | `routes/org/users.py` | same | `role` | audit |
| `user.role_changed` | `routes/org/users.py` | same | `role`: `[old, new]` | audit |
| `password.reset_requested` | `routes/auth/password.py` (Forgot password, no actor); `routes/org/users.py` (an admin's link) | same | `how` (`forgot_password`, `admin_link`) | audit |
| `link.created`, `link.updated`, `link.deleted`, `link.restored`, `link.shared`, `link.unshared` | `routes/links/links.py`, `routes/links/link_sharing.py` | same | `link.shared` adds `share_id`, `viewer_id`, `viewer_name`, `expires_at`, `again`; `link.unshared` adds `viewer_id`; a change of owner (`link.updated`, action `owner_changed`) adds `previous_owner_id`, `owner_name` | notify: shared (the Viewer), updated (the owner; both owners on a change of owner), deleted (the owner); audit: all six |
| `link.spike` | `services/links/alerts.py`: the link's limit refused visitors (once an hour at most) | same | `minute`, `limit_per_minute` | notify (the owner and the workspace's coordinators), audit |
| `report.requested` | `services/admin/reports.py`: `POST /reports`, and the weekly scheduler | same | `report_id`, `label`, `kind`, `format`, `workspace_id`, `range`, `requested_by`, `scheduled`, `repeat_weekly` | reports, audit |
| `report.ready` | `services/admin/reports.py`: a build finished | same | `report_id`, `user_id`, `label`, `kind`, `format`, `file_bytes`, `expires_at`, `email`, `scheduled` | notify (who asked), audit |
| `report.failed` | `services/admin/reports.py`: the last try failed | same | `report_id`, `user_id`, `label`, `attempts`, `reason` | notify (who asked), audit |
| `report.cancelled` | `routes/admin/reports.py` | same | `report_id` | audit |
| `system.warning` | `services/admin/system_health.py`, only in the company with `OPS_COMPANY_DOMAIN` | same | `kind`, `queue`, `count`, `title`, `text` | notify (that company's admins), audit |
| `share.expiring` | `routes/links/link_sharing.py`, `SHARE_REMINDER_HOURS` (24) before a share ends | outbox → `snip.delay` ladder → `snip.events` when due | `share_id`, `link_id`, `viewer_id`, `shared_by`, `expires_at`, `label`, `viewer_name`, `due_at`; no actor | notify (the Viewer and the sharer), audit |
| `invite.expiring` | `services/auth/magic_link.py`, `INVITE_REMINDER_HOURS` (6) before an invite ends | same | `invite_id`, `user_id`, `sent_by`, `expires_at`, `user_name`, `due_at`; no actor | notify (the admin who sent it), audit |
| `trash.erase` | `routes/links/links.py`: a link moved to Trash | outbox → `snip.delay` key `trash.erase` | only `link_id`, `code`, `deleted_at` | trash.erase (not the audit log: it never reaches `snip.events`) |
| `email.send` | `services/notify/mailer.py`, from the API and the notification worker | the default exchange, straight to `email.send`; never the outbox | `template`, `to`, `user_id`, `sealed`, `expires_at`, `priority` | email |
| `click.recorded` | `services/links/clicks.py`: the redirect | Kafka `clicks` | `link_id`, `referrer`, `device`, `country`, `ip_hash`, `is_bot`; `occurred_at` is the click's time | the click writer |

What notify does with each, and the defaults people can change: `services/notify/notifications.py`, `KINDS`.
Nobody is told about their own action, and people who can't sign in are skipped.

## The outbox: an event commits with its change

A request never publishes a business event itself. It adds a row to the `outbox` table inside its own transaction
(`outbox.emit()`), so the change and its event are committed together or not at all (FR-MQ6). The worker's relay
(`services/messaging/outbox.py`, `relay_once`) then, every `OUTBOX_RELAY_SECONDS` (0.5):

- goes company by company (`snip_outbox_companies()`), as "system";
- takes up to 200 unsent rows, oldest first, `FOR UPDATE SKIP LOCKED`, so two relays never take the same row;
- publishes each with publisher confirms (at most `BROKER_TIMEOUT_SECONDS`, 3) and marks it `published_at`.

RabbitMQ down: rows wait (`outbox_waiting` on `/health`). The relay dying after a publish but before marking it:
the row goes again with the same `event_id`, and consumers still do it once. Sent rows are deleted after
`OUTBOX_KEEP_DAYS` (7) by the clean-up job. `emit()` inserts without `RETURNING`: only "system" may read the outbox.

## Doing the work once

Brokers deliver at least once, so a message can arrive twice. The guards:

- **`processed_events`** (`services/messaging/processed_events.py`, `handle_once`): in one transaction, insert
  (consumer, `event_id`) with `ON CONFLICT DO NOTHING`, then do the work, then commit. A row already there → skip,
  and still ack. Failed work rolls the row back too, so a retry can do it. Two copies of a consumer at once: the
  primary key lets one in (FR-ID1, ID3). Rows are deleted after `PROCESSED_EVENTS_DAYS` (30).
- **Unique keys on the results:** `clicks.event_id`, `audit_log` (`audit_log_once_per_event`), `notifications`
  (one per person per event), `email_log.event_id`.
- **Derived ids:** an email a notice sends gets an `event_id` made from the event's id and the person's id
  (`derived_id`), so handling the event twice makes the same email, which the email worker sends once.
- **`later.due`** has no mark of its own: it publishes the same event every time, and the listeners above skip a
  copy they've seen.

## Emails

Code: `services/notify/mailer.py` (making and queueing) and `services/notify/email_worker.py` (sending).

- **Priorities** (FR-N3): sign-in codes and password resets 9; invites, welcome, "password changed" and notices 5;
  digests and report notices 1. A code never waits behind bulk mail, and a retry keeps its priority.
- **Sealed values:** the template's values (the code, the link) travel encrypted in `sealed` (Fernet, with a key
  derived from `JWT_SECRET`). RabbitMQ, its `.dlq` and `email_log` never hold them readable. Changing `JWT_SECRET`
  makes queued emails unopenable: they go to `email.send.dlq`.
- **Expired:** a message past its `expires_at` (a sign-in code that ran out) isn't sent; it goes to the `.dlq`.
- **The mail server's answer:** 250 → sent. 4xx, a timeout or a refused connection → retry. 5xx → straight to the
  `.dlq` (FR-EM3). Every attempt is written to `email_log`.
- **RabbitMQ down:** the API sends the email itself, from the request (503 if that fails too), and skips RabbitMQ
  for `RABBIT_RETRY_SECONDS` (30).
- A message on `email.send` that isn't of type `email.send` is skipped: left from Phases 15 to 19, when business
  events were bound to the queue. `declare_topology()` removes those old bindings (`OLD_BINDINGS`).

## Watching it

- **`/health`**: `rabbitmq` and `kafka` (`active` or `not reachable`), `worker`, `click_queue` (clicks on Kafka not
  saved yet), `click_buffer`, `clicks_lost`, `outbox_waiting`.
- **System health** (`GET /admin/system-health`, only the operator company's admins): every queue from RabbitMQ's
  management API (`RABBITMQ_MANAGEMENT_URL`, as `RABBITMQ_URL`'s user, which needs the `monitoring` tag) and the
  click writer's progress from Kafka. It warns when a `.dlq` holds messages, or when a work queue or the clicks
  grow at every minute mark for `HEALTH_GROWING_MINUTES` (5). Retry and wait queues hold messages on purpose and
  never count as growing. Code: `services/admin/system_health.py`.
- **RabbitMQ's management UI** shows the same queues. Use it to look. Retry dead emails from the Email log page,
  which keeps `email_log` right; purging a queue loses its messages for good.

## Changing it

- **A new event type:** `outbox.emit()` in the same transaction as the change, before its commit. The audit log
  gets it with no work. Add a binding only for a consumer that must act on it; to tell people, add a `Kind` in
  `services/notify/notifications.py` and its key to `notify.inapp`'s bindings.
- **A new consumer:** a `WorkQueue` in `rabbit.QUEUES` (bindings, retry waits), a work function run through
  `rabbit.consume()` with its own consumer name, and a line in `worker.py`'s `CONSUMERS`.
- **Changing a queue's arguments** (retry waits, priority, TTL): RabbitMQ refuses a declare that differs from the
  queue that exists. The API and the worker log it at start, and what comes after it isn't declared. Use a new
  queue name, and list the old one in `OLD_QUEUES` (deleted at start, only if empty). A binding you remove goes in
  `OLD_BINDINGS`.
- **A new delayed job:** never a cron job. Send a message through `snip.delay` that carries what must still be true
  when it arrives, and check it there (`services/messaging/delayed.py`).
- **A new Kafka topic:** add it to `kafka.TOPICS`; it's created at start. Auto-creation is off.
- Then update this page and [`database.md`](database.md) if a table changes.

## Tests

| File | What it proves |
|---|---|
| `tests/messaging/test_messaging.py` | the envelope; `handle_once` (twice → once, per consumer, rolled back on failure, two at once); the topology is declared in code and again changes nothing; old bindings removed; retries, then the `.dlq` with the reason; a broken message straight to the `.dlq`; the clicks topic (3 partitions, 7 days) |
| `tests/messaging/test_delayed_jobs.py` | trash erase after its wait, not for a restored link (AC22); the reminder ladder; reminders dropped when no longer true; the outbox holding an erase while RabbitMQ is down |
| `tests/messaging/test_rabbit_outage.py` | a consumer starts again by itself after RabbitMQ comes back |
| `tests/links/test_click_stream.py` | clicks wait in Kafka while the writer is stopped (AC14); batches of 200; one row per click after a crash (AC15) or a replay (AC16); the buffer, slow sends and a replaced producer |
| `tests/notify/test_emails.py` | sealed values, priorities (AC21), retries then the `.dlq` then a retry that delivers once (AC20), 550 vs 421, the direct send when RabbitMQ is down |
| `tests/notify/test_notifications.py` | one share event twice → one notice, one email, one audit row (AC19); the outbox and its relay; who hears about what |
| `tests/admin/test_system_health.py` | who sees the page; the queue numbers and samples; "growing" and dead-letter warnings, told once |

The tests use the vhost `snip_test` and the topic prefix `snip-test-`, so they never touch development's queues.
