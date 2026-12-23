# The load lab

_Checked against commit `121692a` on 2026-12-24._

`loadtest/` holds the PRD's two labs: the **scaling lab** (Module 2, AC13: how far Postgres alone goes, and what
Redis changes) and the **failure drills** (Module 4, AC24: break one piece at a time while redirects keep
coming). Both run against a throwaway setup, never your real data, and both write their numbers to
`loadtest/results/`, which two scripts turn into self-contained reports.

## The rules

- **Never run the backend tests while the lab runs.** Both use the RabbitMQ vhost `snip_test`
  ([`testing.md`](testing.md)).
- Run everything through `loadtest/env.py`, which points it at the throwaway setup and refuses to run otherwise.
- Your own services keep running untouched. The lab starts its own Kafka and Mailpit; Postgres and RabbitMQ are
  shared, but the lab only uses `snip_load` and `snip_test` on them.
- Keep the computer awake (lid open, on power) during a drill. If it sleeps, the drill stops, puts the lab back
  and says so: timings taken across a sleep mean nothing.
- Stop what the lab started with `python loadtest/lab.py down`, nothing else.

## The throwaway setup

| Piece | The lab uses | Yours |
|---|---|---|
| Database | `snip_load` (same Postgres user and password as `.env`) | your development database |
| Redis | database 14 | 0 (app), 15 (tests) |
| Kafka | its own one-node broker on `127.0.0.1:19092`, topic `snip-load-clicks`, group `snip-load-click-writer` | Homebrew's on `:9092` |
| RabbitMQ | the vhost `snip_test` | `snip` |
| Email | its own Mailpit: SMTP `:11025`, page `http://127.0.0.1:18025` | `:1025` / `:8025` |
| API | port 8001 | 8000 |

`env.py` builds the environment for one command and checks it before running (`snip_load`, Redis 14,
`snip_test`, SMTP 11025): otherwise it stops. Its options:

- `MODE=postgres`: the PRD's Module 2 exactly: `REDIRECT_MODE` and `RATE_LIMIT_BACKEND` both `postgres`.
- `MODE=redis`: Modules 3 and 4: the Redis limiter and link cache, clicks through Kafka.
- `SWITCHED=1`: the drills. The app reaches Postgres and RabbitMQ through the lab's cut-off switches; the monitor
  and the drills' own checks still connect directly.
- Any other `KEY=value` before the command is passed on as a setting (`DB_POOL_SIZE=5`, …).

### `loadtest/lab.py`

```bash
python loadtest/lab.py up                       # start the lab's pieces; wait until each answers
python loadtest/lab.py status
python loadtest/lab.py db [--fresh]             # snip_load from scratch: migrations, one company, 1,000 links
python loadtest/lab.py stop kafka|mailpit       # stop one for real (SIGTERM)
python loadtest/lab.py start kafka|mailpit
python loadtest/lab.py cut postgres|rabbitmq    # drop every connection through that switch
python loadtest/lab.py slow postgres|rabbitmq   # hold every reply 250 ms
python loadtest/lab.py restore postgres|rabbitmq
python loadtest/lab.py down                     # stop them all and delete their data
```

The switches (`loadtest/switch.py`) pass every byte between `127.0.0.1:55432` and Postgres, and
`127.0.0.1:55672` and RabbitMQ. Cutting one is what `docker compose stop` looks like from the app's side: open
connections drop at once and new ones are refused until it's restored. Your own apps use the real ports and
never notice. Each piece's pid and log are in `<temp folder>/snip-lab/`.

`lab.py db` runs the migrations on a new `snip_load`, then `seed_people.py` (one made-up company with an admin, a
coordinator and a member, no passwords) and `seed.py` (one workspace with 1,000 links, `load-0001` …
`load-1000`, all pointing at `https://example.com/<n>`).

## Module 2: the scaling lab (AC13)

Start the API on the throwaway setup with the PRD's pool (4 processes × 5 connections = 20), keeping its log,
then run every level:

```bash
.venv/bin/python loadtest/env.py MODE=postgres DB_POOL_SIZE=5 .venv/bin/uvicorn main:app --host 127.0.0.1 \
    --port 8001 --workers 4 --no-proxy-headers --no-access-log --log-level warning 2> api.log
sh loadtest/run_all.sh postgres                 # about 11 minutes
.venv/bin/python loadtest/limiter_log.py postgres api.log
.venv/bin/python loadtest/report.py             # → loadtest/report.html
```

For Redis mode use `MODE=redis` and `run_all.sh redis`, and also start the worker the same way
(`env.py MODE=redis .venv/bin/python -m worker`).

`loadtest/load.py` sends `GET /<code>` from N closed-loop virtual users: each sends its next request as soon as
the answer comes, so `--users` is how many are in flight. `--links many|one` picks a random link or one hot link;
`--ips many|one` sends a random `X-Forwarded-For` per request or the same one (the lab's API trusts it because
the load comes from `127.0.0.1`, one of `TRUSTED_PROXIES`). `--burst` sends one IP's requests across a minute's
end. `loadtest/monitor.py` samples Postgres every half second meanwhile: connections and what they wait for, CPU,
then rows written, dead tuples, WAL and saved clicks. Each run goes to `loadtest/results/<mode>/<label>.json`.

| Run (`run_all.sh`) | Users | Time | Links / IPs |
|---|---|---|---|
| `run1-10-users` | 10 | 60 s | many / many |
| `run2-hot-row` | 100 | 60 s | one / one |
| `level-100-users` | 100 | 60 s | many / many |
| `run3-500-users` | 500 (6 load processes) | 60 s | many / many |
| `run4-1000-users` | 1,000 (6 load processes) | 300 s | many / many |
| `run5-burst` | 50, from :58 to :02 | 4 s | one link, one IP |

**What it found** (16 Dec 2026; the full write-up is `loadtest/findings.html`):

- Postgres only: about 2,400 redirects a second, p95 under 100 ms up to 100 users. It broke between 100 and 500
  users: throughput stayed near 2,100/s while p95 passed 500 ms, then 1 s.
- The limit was the API processes' CPU, not Postgres, which averaged under one active connection.
- Under load the rate limits silently stopped: checks ran out of their 100 ms and failed open, for 41% of redirects
  at 500 users and 71% at 1,000. Skipped checks are now counted and shown on `/health`.
- One IP on one link turned its counter rows into a queue of row locks (up to 17 waiting).
- The fixed one-minute window let 600 requests through in 4 seconds against a 300-a-minute limit; the sliding
  window fixed that (300).
- With the limiter, the cache and the clicks in Redis: 6,250/s at 100 users (p95 27 ms), no lock waits. At 1,000 users
  Redis ran out of client connections until the pool was made larger and blocking (up to 500 per process, waiting up to
  100 ms for a free one).
- Every redirect's click was saved in every run (AC9).

## Module 4: the failure drills (AC24)

```bash
python loadtest/lab.py up && python loadtest/lab.py db
.venv/bin/python loadtest/env.py MODE=redis SWITCHED=1 .venv/bin/python loadtest/drills.py <drill>
.venv/bin/python loadtest/report4.py            # → loadtest/module4.html
```

Each drill starts its own API (4 processes, as in run 4) and worker on the throwaway setup, sends redirects the
whole time, breaks one piece on purpose and checks what the PRD expects:

| Drill | What breaks | What must hold |
|---|---|---|
| `postgres` | Postgres cut for 60 s | cached redirects keep answering 302; clicks wait in Kafka and arrive after |
| `rabbitmq` | RabbitMQ cut for 60 s | redirects still 302; events wait in the outbox and go out after; a sign-in code asked for meanwhile is emailed directly |
| `kafka` | the lab's Kafka stopped for 60 s | redirects still 302; each API process keeps its clicks and sends them after |
| `overflow` | the same at 200 redirects a second, with the old 1,000-click buffer | where the buffer runs out: clicks past it are counted and logged as lost, never silently |
| `kill` | the click writer killed with `kill -9` mid-batch, five times | what it hadn't acknowledged comes again; one row per click |
| `otp` | a sign-in code asked for during a 500-email blast | the code goes first (priority) |
| `mail` | the mail server down for 12 minutes | retries at +10 s, +1 min, +10 min; the first batch lands in `email.send.dlq`, and Retry sends each once |

Each writes `loadtest/results/module4/drill-<name>.json`: what was done and when, every reading, the checks and
the verdict. Nobody real gets an email: they all go to the lab's Mailpit. `drills.py count-log` adds the lost and
buffered clicks from an API log to a load run's result (`/health`'s counters are per process).

**What it found** (the full write-up is `loadtest/findings4.html`):

- Under the Module 2 load (1,000 users, 5 minutes) the redirect's p95 was 221 ms, against 761 ms for the Module 2 build
  and 236 ms for Module 3's under the same load, with Postgres at most one busy connection. The click queue peaked at
  8,623 and was empty 0.4 s after the load stopped. No click was lost: 1,945,601 saved of 1,945,601.
- Redirects answered 302 through every outage, and every event and email got through, once.
- The drills found three bugs, all fixed with tests: the worker's consumers didn't come back after RabbitMQ did;
  an API process could lose every click after Kafka restarted (the producer is now replaced); and Retry could show
  a delivered email as still queued.
- They also found that the old 1,000-click buffer could run out, and that redirects waited on a Kafka that was
  down. Phase 25 fixed both (Kafka counts as down only after an error or 3 slow sends in a row; 20,000 clicks per
  process), and Phase 26 ran the full load and both Kafka drills again: no click lost, and p95 5.5 ms during the
  Kafka outage.
- With 20,000 places, a Kafka outage longer than about 12 s at full load would still overflow the buffer
  ([`known-limits.md`](known-limits.md)).

`loadtest/results/module4/phase23/` keeps the runs from before the Phase 25 fixes, so the report can show before
and after.

## Reports

| Report | Built by | From |
|---|---|---|
| `loadtest/report.html`, with the write-up `loadtest/findings.html` | `loadtest/report.py` | `loadtest/results/postgres/`, `loadtest/results/redis/` |
| `loadtest/module4.html`, with the write-up `loadtest/findings4.html` | `loadtest/report4.py` | `loadtest/results/` |

Both pages are self-contained (the scripts draw the charts as SVG), open offline and print; `module4.html` also shows
every chart as a table. Rebuild them after a new run; the write-ups are written by hand after looking at the numbers.

## Tests

`tests/lab/` tests the lab's own tools: a drill stops cleanly and still cleans up, traffic skips late sends
instead of bursting, a failed step never starts a scheduled outage, and the switch passes, cuts, slows and
restores.
