# Environment guardrails

_Checked against commit `121692a` on 2026-12-24._

Rules for the machine Snip runs on: what the tests and the load lab may touch, the owner's services, and the
ports. The details are in [`../testing.md`](../testing.md), [`../load-lab.md`](../load-lab.md) and
[`../working-rules.md`](../working-rules.md).

### E1. Never run the backend tests while a load-lab drill or a throwaway stack runs

- **Why:** the tests and the lab both use the RabbitMQ vhost `snip_test`.
- **If broken:** the lab's worker takes the tests' messages, or the tests take the lab's: tests fail at random, and
  the drill's numbers are wrong.
- **Safe way:** check first, and wait until nothing shows:

  ```bash
  ps -axo pid,command | grep -E "loadtest/|drills\.py|python -m worker|uvicorn" | grep -v grep
  ```

  An owner's own API or worker on the vhost `snip` is fine; one started through `loadtest/env.py` is not.
- **Test:** none: nothing checks for a running drill.

### E2. The tests keep to their own copies

- **Why:** before every test the database is refilled and Redis is emptied.
- **If broken:** the app's data, or the lab's, is wiped.
- **Safe way:** keep what `tests/conftest.py` sets: a new database `snip_test_<random>` and its own login, Redis
  database 15, the vhost `snip_test`, Kafka topics starting with `snip-test-`, a new `JWT_SECRET`, signing key and
  reports folder in temporary folders, and an SMTP port nothing listens on. Never point a test at Redis 0 or 14,
  the vhost `snip` or the `clicks` topic.
- **Test:** the tests' Redis client asserts database 15 before emptying it
  ([`database.md`](database.md), D5, for the Postgres side).

### E3. The load lab runs only through `loadtest/env.py`

- **Why:** the load runs and drills add millions of clicks, reset counters, and cut Postgres and RabbitMQ.
- **If broken:** the development database fills with test clicks, or an outage drill hits the owner's apps.
- **Safe way:** every lab command goes through `loadtest/env.py`, which refuses to run unless it points at
  `snip_load`, Redis 14, the vhost `snip_test` and SMTP 11025. Start the lab's pieces with
  `python loadtest/lab.py up` and stop them with `python loadtest/lab.py down`. Keep the computer awake during a
  drill: after a sleep, a drill stops and puts the lab back.
- **Test:** `tests/lab/test_lab_drills.py` (a drill that's stopped still cleans up; a failed step never starts an
  outage; slow mode holds each reply) and `tests/lab/test_lab_switch.py` (the switch passes, cuts and restores).

### E4. Never stop the owner's services

- **Why:** Postgres, Redis, RabbitMQ, Kafka and Mailpit are the owner's, and their own API, worker or web app may
  be running.
- **If broken:** the owner's work stops, or their data is lost.
- **Safe way:** stop only the processes you started, by their process id. The lab starts its own Kafka and Mailpit, and
  puts cut-off switches in front of Postgres and RabbitMQ, so a drill never stops the real ones; `loadtest/lab.py` only
  stops a piece whose pid file and command line are its own. Don't restart, reconfigure or empty a service unless the
  owner asks.
- **Test:** `test_switch_passes_cuts_and_restores`, `test_real_service_missing_closes_the_connection`
  (`tests/lab/test_lab_switch.py`).

### E5. Use your own ports

- **Why:** two programs can't listen on one port, and a program on the wrong port talks to the wrong data.
- **If broken:** a server fails to start, or a test run, the lab and an experiment answer for each other.
- **Safe way:** keep to this table, and run experiments on other ports, for example the API on 8100 and the web
  app on 3100 ([`../working-rules.md`](../working-rules.md)).

| Who | Ports |
|---|---|
| The owner's services | Postgres 5432, Redis 6379, RabbitMQ 5672 (management 15672), Kafka 9092 and 9093, Mailpit 1025 and 8025 |
| Snip in development | the API 8000, the web app 3000, XYZ 3002 |
| The load lab | its API 8001, its Kafka 19092, its Mailpit 11025 and 18025, the switches 55432 (Postgres) and 55672 (RabbitMQ) |
| Docker | the API 8000, the web app 3000, Mailpit 8025, RabbitMQ's management 15672, all on `127.0.0.1`; move them with `SNIP_API_PORT`, `SNIP_WEB_PORT`, `SNIP_MAIL_PORT` and `SNIP_MQ_UI_PORT` |

- Docker's defaults clash with the development servers and the owner's Mailpit and RabbitMQ: move them when both
  run. Don't move Docker's API to 8001 while the lab runs.
- Redis databases: 0 for the app, 14 for the lab, 15 for the tests.
- **Test:** none.
