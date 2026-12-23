# Messaging guardrails

_Checked against commit `121692a` on 2026-12-24._

Rules for Kafka, RabbitMQ, the outbox and the worker. The details are in [`../messaging.md`](../messaging.md) and
[`../worker.md`](../worker.md).

### M1. The click writer tells Kafka a batch is done only after Postgres has saved it

- **Why:** a writer that dies between the two reads the batch again, and the unique ids (M2) make that harmless.
  Telling Kafka first would lose the batch.
- **If broken:** a crash or a deploy loses clicks without a trace (AC15).
- **Safe way:** save the batch in one transaction, then `commit()` the offsets. `enable_auto_commit` stays
  `False` (`services/links/clicks.py`).
- **Test:** `test_ac15_a_writer_killed_between_saving_and_committing_leaves_exactly_one_row_per_click`,
  `test_if_postgres_fails_the_writer_reads_the_same_clicks_again`,
  `test_the_writer_saves_at_most_200_per_batch_and_commits_after_each` (`tests/links/test_click_stream.py`).

### M2. Every click keeps the one id it was given at the redirect

- **Why:** a click can reach the writer twice (Kafka resends, the API's buffer resends, a replay). `clicks.event_id`
  is unique and the writer inserts with `ON CONFLICT DO NOTHING`, so a repeat changes nothing.
- **If broken:** clicks are counted twice, and replaying the topic doubles the stats (AC9, AC16).
- **Safe way:** make the ULID once, when the redirect answers, and keep it through the buffer and every resend.
  Keep the unique index.
- **Test:** `test_ac16_replaying_5000_saved_clicks_changes_no_row_counts`, `test_every_302_has_exactly_one_click_row`.

### M3. An event is saved in the same transaction as its change

- **Why:** publishing after the commit loses the event if the API dies in between; publishing before it sends
  events for changes that never happened.
- **If broken:** a share with no notice or audit row, or a notice for a share that was never saved.
- **Safe way:** `outbox.emit(db, …)` inside the request's transaction, before its commit; the worker's relay
  publishes it. Never publish an event from a request directly. (A request's emails are the one exception:
  `queue_email()` publishes to `email.send` at once, and sends the email itself when RabbitMQ doesn't take it.)
- **Test:** `test_an_event_is_saved_with_its_change_or_not_at_all`, `test_every_link_change_publishes_its_event`
  (`tests/notify/test_notifications.py`).

### M4. Every consumer does each message's work once

- **Why:** RabbitMQ delivers at least once: a relay or a consumer that dies before its acknowledgement sends a
  message again.
- **If broken:** two notices, two emails or two audit rows for one share (AC19).
- **Safe way:** run the work through `handle_once` with the consumer's own name: it saves `(consumer, event_id)`
  in `processed_events` in the same transaction as the work. Or give the result a unique key (`clicks.event_id`,
  `email_log.event_id`, one audit row per event).
- **Test:** `test_the_same_event_twice_does_the_work_once`, `test_each_consumer_handles_the_event_once_for_itself`,
  `test_two_copies_of_a_consumer_at_once_still_do_the_work_once`,
  `test_failed_work_is_rolled_back_with_its_mark_so_a_retry_can_do_it` (`tests/messaging/test_messaging.py`), and
  `test_ac19_publishing_the_same_share_event_twice_makes_one_notice_one_email_and_one_audit_row`.

### M5. Never change an existing queue's settings in place

- **Why:** RabbitMQ refuses to declare a queue again with other arguments (retry waits, priority, dead letters).
- **If broken:** start-up logs "Couldn't set up rabbitmq at start-up", and the queues and bindings after the refused
  one aren't declared. `/health` only checks that RabbitMQ answers, so it still says `active`: only the log shows it.
- **Safe way:** give the queue a new name, and list the old one in `OLD_QUEUES` (deleted at start, only once empty)
  and any binding you remove in `OLD_BINDINGS` (`services/messaging/rabbit.py`).
- **Test:** `test_the_topology_is_declared_in_code_and_declaring_again_changes_nothing`,
  `test_declaring_removes_the_bindings_an_older_version_made`. No test changes a queue's settings: try it on the
  `snip_test` vhost first.

### M6. Nothing is lost without a trace

- **Why:** a broken message, a full buffer or failing work must show up somewhere a person can look.
- **If broken:** clicks, emails or reports vanish, and nobody knows.
- **Safe way:** RabbitMQ work that keeps failing, or can't be read, ends in its queue's `.dlq` with the reason. A
  click the buffer can't hold is counted on `/health` and logged as lost. A broken click message is logged and
  skipped, so it doesn't stop the rest.
- **Test:** `test_a_failing_message_is_retried_then_lands_in_the_dlq_with_the_reason`,
  `test_a_broken_message_goes_straight_to_the_dlq` (`tests/messaging/test_messaging.py`),
  `test_when_the_buffer_is_full_a_click_is_lost_and_counted`, `test_a_broken_message_is_skipped_and_the_rest_are_saved`.

### M7. Messages carry no secrets

- **Why:** RabbitMQ keeps messages on disk, shows them in its management page and keeps failed ones in `.dlq`.
- **If broken:** codes and one-time links can be read by anyone who can see the broker.
- **Safe way:** events carry ids, not codes or tokens. An email's codes and links travel sealed and are opened only
  by the worker, right before it renders them.
- **Test:** `test_invites_resets_and_admin_actions_publish_events_without_any_secret`,
  `test_the_code_and_links_are_sealed_inside_the_message`, `test_a_tampered_sealed_value_fails_for_good`.

### M8. A sign-in code never waits behind bulk mail

- **Why:** a code lasts 10 minutes; a digest can wait.
- **If broken:** with a few hundred digests queued, people can't sign in (AC21).
- **Safe way:** `email.send` is a priority queue: codes and resets 9, other mail 5, digests 1 (`KINDS` in
  `services/notify/mailer.py`). A new email gets its priority there; a retry keeps it.
- **Test:** `test_ac21_with_500_digests_queued_a_sign_in_code_requested_afterwards_is_sent_first`,
  `test_each_kind_of_email_has_its_priority`, `test_a_retried_code_keeps_its_priority` (`tests/notify/test_emails.py`).

### M9. A delayed job checks, when it arrives, that it should still run

- **Why:** a message can't be taken back out of RabbitMQ, so nothing is ever cancelled.
- **If broken:** a restored link is erased after 30 days, or a reminder goes out for a share that changed (AC22).
- **Safe way:** each delayed message carries what was true when it was sent (the link's `deleted_at`, the share's
  id and end date, the invite's id and end date), and the worker does nothing if that changed
  (`services/messaging/delayed.py`).
- **Test:** `test_ac22_the_delayed_message_erases_a_trashed_link_but_not_a_restored_one`,
  `test_a_share_reminder_checks_the_share_is_still_the_same_when_it_arrives` (`tests/messaging/test_delayed_jobs.py`).

### M10. Topics and queues are declared in code

- **Why:** a typo in a topic name must fail, not make a new empty topic. The tests and the lab rely on their own
  names (`KAFKA_TOPIC_PREFIX`, the vhost `snip_test`).
- **If broken:** clicks go to a topic nobody reads, or the tests read the app's messages.
- **Safe way:** add a topic to `kafka.TOPICS` and a queue to `rabbit.QUEUES`; both are declared at start. Kafka's
  `auto.create.topics.enable` stays `false`.
- **Test:** `test_the_clicks_topic_is_created_once_in_code`, `test_clicks_topic_has_three_partitions_and_seven_days`
  (`tests/messaging/test_messaging.py`).
