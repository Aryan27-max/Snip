# The worker

_Checked against commit `121692a` on 2026-12-24._

The worker (`worker.py`) does the work a request must never wait for: saving clicks, sending emails, writing the
audit log, building reports, erasing old links, and watching the queues. It runs **jobs** (every few seconds) and
**consumers** (waiting for RabbitMQ messages), side by side in one asyncio process. Several workers can run at
once.

```bash
.venv/bin/python -m worker      # Ctrl+C stops it cleanly
```

In Docker it's the `worker` container (`python -m worker`), with the same image and settings as the API.

## Starting and stopping

- **On start** it declares RabbitMQ's exchanges and queues and Kafka's topics (`prepare()` in
  `services/messaging/brokers.py`, the same as the API). That never fails: a broker that's down is logged, and the
  jobs and consumers that need it keep trying. Then it logs `Worker started with jobs: …; consumers: …`.
- **A job that fails** is logged with its traceback and run again after its own interval, or after
  `FAILED_PAUSE_SECONDS` (5) if that's longer, so a database or broker that's down isn't hammered. One failing job
  never stops the others.
- **A consumer that stops** (RabbitMQ went away for good) is started again 5 seconds later. Short broker restarts
  are handled inside, by a robust connection.
- **Ctrl+C or SIGTERM** wakes every job early and stops every consumer. The click writer leaves its Kafka group, so
  another worker takes its partitions at once. Then the Redis and RabbitMQ connections close, and it logs `Worker
  stopped`. A message that was being worked on and wasn't acknowledged goes back to its queue.

## The jobs

| Job | Every | What it does | Code | If no worker runs |
|---|---|---|---|---|
| heartbeat | 5 s | writes `worker:heartbeat` to Redis, which expires after 15 s | `worker.py` | `/health` says the worker is down |
| outbox relay | 0.5 s (`OUTBOX_RELAY_SECONDS`) | sends the events requests saved in the `outbox` table to RabbitMQ and marks them sent: 200 at a time, per company. A full batch means more are waiting, so it goes again at once | `services/messaging/outbox.py` | events wait in the table (`/health`: `outbox_waiting`) |
| save clicks | back to back (each run waits up to 1 s for clicks) | the click writer: reads clicks from Kafka and saves them, up to `CLICK_BATCH` (200) per INSERT, and commits its place in Kafka only after Postgres has them | `services/links/clicks.py` (`ClickWriter`) | clicks wait in Kafka (`/health`: `click_queue`). With `REDIRECT_MODE=postgres` the redirect saves clicks itself |
| cleanup | 300 s | deletes what can never be used again (below) | `services/cleanup.py` | tables grow; nothing breaks |
| weekly reports | 60 s (`REPORT_SCHEDULE_SECONDS`) | makes the weekly reports that are due, as if each person had asked | `services/admin/reports.py` (`run_schedules`) | weekly reports are late |
| system health | 10 s (`HEALTH_SAMPLE_SECONDS`) | samples every queue (RabbitMQ's management API) and the click lag (Kafka); keeps the last hour in Redis; tells the operator company's admins when a dead letter appears or a queue keeps growing | `services/admin/system_health.py` | the System health page goes stale |

## The consumers

| Consumer | Queue | Prefetch | Retries | What it does | Code |
|---|---|---|---|---|---|
| emails | `email.send` | `EMAIL_PREFETCH` (1) | +10 s, +1 min, +10 min, then `email.send.dlq` | opens the sealed values, renders the template, sends it over SMTP, and logs every attempt in `email_log`. Sign-in codes go first (priority) | `services/notify/email_worker.py` |
| notifications | `notify.inapp` | 10 | +5 s, +30 s, +2 min, then `notify.inapp.dlq` | decides who should hear about an event and how (in the app, by email or both, as each person chose) | `services/notify/notifications.py` |
| audit | `audit.write` | 10 | +5 s, +30 s, +2 min, then `audit.write.dlq` | one `audit_log` row per event | `services/admin/audit.py` |
| reports | `reports.build` | 1 | +30 s, +2 min, +10 min, then "failed" and `reports.build.dlq` | builds the PDF or CSV as the person who asked, then `report.ready` | `services/admin/reports.py` |
| trash erase | `trash.erase` | 10 | +1 min, +10 min, +1 h, then `trash.erase.dlq` | a link's days in Trash are over: erase it, unless it was restored | `services/messaging/delayed.py` |
| delayed jobs | `later.due` | 20 | a failed check is tried again a minute later, 10 times at most, then `later.due.dlq` | a reminder hops down the wait queues until it's due; then, if it's still true, it goes out as `share.expiring` or `invite.expiring` | `services/messaging/delayed.py` |

**Each piece of work is done once**, however often RabbitMQ delivers the message: a consumer writes a
`processed_events` row (consumer name, event id) in the same transaction as its work, and skips an event it has
already done. The names are `email`, `notify`, `audit`, `reports` and `trash.erase`. `later.due` keeps no marks of
its own: a reminder keeps its event id all the way, so the consumers after it do it once. Queues, retries and
message types are all in [`messaging.md`](messaging.md).

## What the clean-up job deletes

It works one company at a time, as `system` inside it (row-level security), every 5 minutes:

| What | When |
|---|---|
| sessions | past their end, or idle longer than `SESSION_IDLE_MINUTES` |
| sign-in codes | expired |
| reset links | expired. Expired invite links stay, so the Users page can show "expired" |
| Login with Snip codes | expired |
| rate-limit windows | ended (the Postgres limiter only; Redis keys expire by themselves) |
| `processed_events` | older than `PROCESSED_EVENTS_DAYS` (30) |
| idempotency keys | older than `IDEMPOTENCY_HOURS` (24) |
| outbox rows | sent more than `OUTBOX_KEEP_DAYS` (7) ago. Unsent rows always stay |
| reports | a ready report's file after `REPORT_LINK_DAYS` (7) (it becomes "expired"); reports older than `REPORTS_KEEP_DAYS` (30), with their files; files with no report; reports still waiting after a day ("failed") |
| links in Trash | the safety net: a link whose erase message never came is erased `TRASH_BACKSTOP_HOURS` (24) after its time, with its clicks and history, and the redirect cache forgets its code |

None of it is needed for safety, since every check already looks at the time. It keeps the tables small.

## Running several workers

- **RabbitMQ** gives each message to one consumer, so the queues are shared out.
- **Clicks:** the topic's 3 partitions are split between the workers in the group `click-writer`. More than 3
  workers: the extra ones get no partitions and wait.
- **Outbox relay and weekly reports** take rows with `FOR UPDATE SKIP LOCKED`, so two workers never take the same.
- **System health** is sampled by one worker at a time: a Redis lock (`snip:health:sampler`) that lasts about 9 s.
- **Cleanup** only deletes, so two workers just find less to do.

## Watching it

- `/health` shows `worker` (the heartbeat), `outbox_waiting`, `click_queue` and the brokers.
- The admins of the company that runs Snip see every queue on the System health page.
- Log lines to know: `Job 'x' failed; trying again in Ns` (with the traceback), `Consumer 'x' stopped; starting it
  again in 5s`, `Saved a batch of N click(s) from Kafka`, `Cleaned up: …`.

## Tests

| Part | Tests |
|---|---|
| outbox, events, done-once | `tests/messaging/test_messaging.py`, `tests/messaging/test_rabbit_outage.py` |
| trash erase and reminders | `tests/messaging/test_delayed_jobs.py` |
| the click writer | `tests/links/test_click_stream.py` |
| emails and notifications | `tests/notify/test_emails.py`, `tests/notify/test_notifications.py` |
| reports and schedules | `tests/admin/test_reports.py` |
| system health | `tests/admin/test_system_health.py` |
| the clean-up job | `tests/auth/test_sessions.py` (`test_cleanup_removes_ended_sessions_and_expired_codes`) and the tests of each part |

Adding a job or a consumer: [`playbooks.md`](playbooks.md).
