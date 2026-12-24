# Testing

_Checked against commit `39ba775` on 2026-12-24._

Three sets of tests: the backend's (pytest, in `tests/`), the web app's main flows in a real browser (Playwright, in
`e2e/`), and XYZ's (Node's test runner, in `xyz/tests/`). The last full backend run, on 2026-12-24, passed all 774.
GitHub runs the backend tests, and the web app's lint and build, on every push to `main` and every pull request
([CI](#ci), below). Every install takes its Python packages from the [lock files](#the-lock-files).

```bash
.venv/bin/pip install -r requirements-dev.lock    # the pinned packages: once, and again when a lock file changes
.venv/bin/pytest                                  # every backend test
.venv/bin/pytest tests/auth                       # one folder
.venv/bin/pytest tests/links/test_redirects.py -k gone    # one file, tests whose names match
cd e2e && npm test                                # Playwright, against a running docker compose stack
cd xyz && npm test                                # XYZ's token and cookie checks
```

**Never run the backend tests while a load-lab drill or a throwaway stack runs:** both use the RabbitMQ vhost
`snip_test`. Check first:

```bash
ps -axo pid,command | grep -E "loadtest/|drills\.py|python -m worker|uvicorn" | grep -v grep
```

## What the backend tests need

- **The pinned packages** in `.venv`, from `requirements-dev.lock` (the command above).
- **Postgres** running, and the owner account (`MIGRATIONS_DATABASE_URL`, else `DATABASE_URL`) allowed to create
  databases and roles. A local Homebrew Postgres is.
- **Redis**, **RabbitMQ** and **Kafka** running. The run stops at once with a message saying which is down.
- RabbitMQ's vhost `snip_test`, which the `snip` user may use (once, as in `README.md`, "Setting up Redis, RabbitMQ
  and Kafka"):

```bash
rabbitmqctl add_vhost snip_test
rabbitmqctl set_permissions -p snip_test snip '.*' '.*' '.*'
```

## How a run keeps to itself

`tests/conftest.py` runs before any app code and sets the environment, which wins over `.env`
([`config.md`](config.md)):

| Part | The tests use | Never touched |
|---|---|---|
| Postgres | a new database `snip_test_<random>`, migrated with Alembic at the start and dropped at the end | your development database |
| The app's login | a new login of the same name, a plain member of `snip_app` (`NOSUPERUSER NOBYPASSRLS`), dropped at the end. Only the SCRAM hash of its made-up password is sent to Postgres | `snip_app`'s own password |
| Redis | database 15, emptied before every test (a check refuses any other number) | database 0 (the app) and 14 (the lab) |
| RabbitMQ | the vhost `snip_test` | the vhost `snip` |
| Kafka | topics whose names start with `snip-test-` | the `clicks` topic |
| Secrets and files | a new `JWT_SECRET`, a new signing key and a reports folder, in temporary folders | `.env`'s secrets, `keys/`, `report_files/` |
| Email | an SMTP port nothing listens on | your mail catcher and real inboxes |
| Settings | `BCRYPT_ROUNDS=4` (fast), `TRASH_ERASE_SECONDS=2`, no Google, no operator company, longer Redis and Kafka timeouts | |

The app runs as `snip_app`, exactly as in real life, so **row-level security applies to every test request**.

## Before every test

Autouse fixtures in `tests/conftest.py`:

- **`fresh_data`**: empties every table except `roles` and puts back the same small world
  (`helpers.reset_and_seed()`), then empties Redis database 15. Every test starts clean, so tests run in any order.
- **`clicks_go_to_the_buffer`**: the redirect's clicks wait in the API's buffer, as when Kafka is down, because
  FastAPI's `TestClient` runs each request on a new event loop and a Kafka producer can't outlive its loop.
  `helpers.drain_clicks()` then does the rest for real: buffer → Kafka → the click writer → Postgres.
- **`emails_go_to_the_outbox`**: the API's emails go to the list `helpers.OUTBOX` instead of RabbitMQ (the same
  event-loop reason). `helpers.deliver_outbox()` publishes them to the test vhost when a test wants the real email
  worker.

Events the API saves in the `outbox` table stay there: no relay runs. `helpers.outbox_events()` and
`helpers.later()` read them back, and the messaging tests call `outbox.relay_once()` when they need RabbitMQ.

**The seeded world** (described at the top of `tests/helpers.py`): two companies. The main one has an admin, a
coordinator, a member and a member who never activated their invite; the other has its admin. Two Snip Cloud
projects: XYZ (with two redirect addresses, the admin tagged `admin` and the coordinator `viewer`) and one of the
other company's.

## The helpers

`tests/helpers.py` (on the Python path through `pytest.ini`):

| Helper | Does |
|---|---|
| `api()` | a fresh "browser": a `TestClient` with its own cookie jar |
| `as_user(id)` | headers for one request as a seeded person: their session cookie and the CSRF header |
| `signed_in(email)` | a browser that holds a session cookie and sends `X-CSRF-Token`, as Snip's pages do |
| `new_session(id, …)`, `csrf_for(secret)` | a session row as a sign-in would make it (columns like `expires_at` as SQL), and its CSRF value |
| `set_password(id)`, `put_login_code(id, …)` | a known password (`helpers.PASSWORD`) or a waiting emailed code (`helpers.LOGIN_CODE`) |
| `sql(query, …)`, `one(query, …)` | SQL as the tables' owner, past the policies: for setting up and checking |
| `as_app(query, company=…, user=…, role=…)` | SQL as `snip_app` inside a context: row-level security on its own |
| `pkce()`, `authorize_request(…)`, `get_code(…)`, `swap(…)`, `snip_public_key()` | Login with Snip, step by step |
| `drain_clicks()`, `skip_old_clicks()` | clicks through Kafka; skipping clicks earlier tests left on the topic |
| `deliver_outbox()`, `outbox_events()`, `later()` | emails and events, as above |

Never write a real person's password, or a real key, in a test: the helpers make them up for each run.

## The folders

| Folder | Tests |
|---|---|
| `tests/auth/` | sign-up, sign-in, codes, sessions, CSRF, resets; Google; Login with Snip's authorize, token and discovery |
| `tests/org/` | the Users page and invites, workspaces, Snip Cloud, roles (and that the web app's permission table matches), row-level security |
| `tests/links/` | links, sharing and stats, QR codes and "Test the redirect", the redirect (tests that depend on `REDIRECT_MODE` run in both), the click stream |
| `tests/notify/` | emails through RabbitMQ (priority, retries, the dead-letter queue, the Email log), in-app notifications |
| `tests/admin/` | reports, `/health`, System health |
| `tests/messaging/` | events and the outbox, done-once, delayed jobs, RabbitMQ outages |
| `tests/lab/` | the load lab's own tools: drills and the fault switch ([`load-lab.md`](load-lab.md)) |
| `tests/` | idempotency keys and rate limits |

Each acceptance criterion (AC1 to AC24) and the test that proves it: [`overview.md`](overview.md).

## Writing a test

- Name it as a sentence of what must be true: `test_an_admin_cant_sign_in_with_a_code_alone`.
- Use the seeded world and the helpers; make anything else the test needs inside it.
- Go through the API, as a browser would (`api()`, `as_user()`), and check the result in the database with
  `sql()` or `one()`.
- A test that needs Kafka or RabbitMQ for real uses the helpers above, never the development brokers' names.
- Time: services that read the clock are moved in the tests through their own `now()` where they have one (for
  example `services/admin/reports.py`). Otherwise set times in the rows (`expires_at=…`).

## The e2e tests

`e2e/tests/main-flows.spec.ts` drives Chromium through Snip's main flows, one step after another:

1. Sign up a company with an emailed code (AC1).
2. The admin invites a coordinator; a resent invite stops the old link; the new one activates (AC3).
3. The coordinator signs in, makes a workspace and a short link, and the link redirects (AC9); sign out and in.

Each run makes a company on a made-up domain, so it can run again on the same stack. It reads the emails from
Mailpit's API (`e2e/tests/mailpit.ts`).

```bash
INVITE_RESEND_SECONDS=1 docker compose up --build -d
cd e2e && npm install && npx playwright install chromium && npx playwright test
```

The resend step needs `INVITE_RESEND_SECONDS=1` on the stack. `SNIP_WEB`, `SNIP_API` and `SNIP_MAIL` change the
addresses (default ports 3000, 8000 and 8025). Against your own
dev servers instead of Docker: the web app must be a production build (`npm run build && npm start`), and the API
needs `APP_BASE_URL=http://localhost:3000` and `INVITE_RESEND_SECONDS=1`. Delete the companies a run made
afterwards.

## XYZ's tests

`cd xyz && npm test` runs 22 tests: every check XYZ makes on Snip's ID token, and its signed cookies
([`xyz.md`](xyz.md)).

## CI

`.github/workflows/ci.yml` runs on GitHub (GitHub Actions) on every push to `main` and every pull request. The
"Run workflow" button in the repository's Actions tab runs it by hand, on any branch. Two jobs run side by side:

| Job | Steps | The same on your machine |
|---|---|---|
| **Backend tests** | Python 3.14, as in the `Dockerfile`. Installs `requirements-dev.lock` into `.venv`, checks the lock files (below), runs `.venv/bin/pytest` | `.venv/bin/pytest` |
| **Web app lint and build** | Node 24, as in `frontend/Dockerfile`. In `frontend/`: `npm ci`, `npm run lint`, `npm run build` | the same three commands |

The backend job first starts Postgres 18, Redis 8, RabbitMQ 4.4 (with its management API, which System health
reads) and Kafka 4.4 in containers, from the images in `docker-compose.yml`, and waits until each one's health
check passes. They live only as long as the run. `tests/conftest.py` then works as it does on a laptop: its own
database and login, Redis database 15, the vhost `snip_test` and topics named `snip-test-*`. RabbitMQ makes the
vhost when it starts (`RABBITMQ_DEFAULT_VHOST`), with every permission on it for the user `snip`.

- **No real secret is used.** The Postgres and RabbitMQ passwords in the file (`ci-only-not-a-secret`) belong to
  containers only that run can reach, and the tests make their own `JWT_SECRET` and signing key. Never copy a
  `.env` value into the workflow. A real secret, if CI ever needs one, goes in the repository's Actions secrets.
- **Row-level security still applies.** The Postgres user `snip` is a superuser there, as the database's owner,
  but the app logs in as the run's own plain member of `snip_app`, as everywhere else.
- **The actions are pinned to a commit**, with the version in a comment: a tag like `v7` can later point at other
  code. To move one to a new release, put in that release's commit, and change the comment:
  `gh api repos/actions/checkout/commits/v7.0.1 --jq .sha` prints the one for `actions/checkout` v7.0.1.
- The workflow may only read the repository (`permissions: contents: read`). A newer push to a pull request stops
  the run still going for its older commit; every push to `main` gets a full run of its own.
- Not in CI: the Playwright tests, which need the whole Docker stack, and XYZ's tests.

When a run fails, open it in the Actions tab: each step has its own log, and pytest names the failing test. Run
the same command on your machine to see it there.

## The lock files

`requirements.txt` and `requirements-dev.txt` are the readable lists: what Snip uses, each with the lowest version
it may be (`>=`). A lock file pins every package, the ones those pull in too, to one exact version (`==`), so every
install gets the packages the tests passed with, and a new release can't change a build overnight.

| File | Holds | Installed by |
|---|---|---|
| `requirements.lock` | every package the API and the worker need | the `Dockerfile`, so the API image has no test tools |
| `requirements-dev.lock` | the same, with the same versions, plus pytest and zxing-cpp and what they need | CI, and your `.venv` |

They are plain `pip freeze` output from a fresh venv that holds one list and nothing else, so no extra tool is
needed. The trade-off: no comment says why each package is there, and there are no hashes. The locks come out the
same on macOS and Linux, so one pair serves your laptop, CI and the Docker image.

**Adding or updating a package:** change the `.txt` file, remake both locks in a throwaway venv, install them into
`.venv`, and run the tests. Commit the `.txt` and both `.lock` files together.

```bash
rm -rf /tmp/snip-lock && .venv/bin/python -m venv /tmp/snip-lock
/tmp/snip-lock/bin/pip install -r requirements.txt && /tmp/snip-lock/bin/pip freeze > requirements.lock
/tmp/snip-lock/bin/pip install -r requirements-dev.txt && /tmp/snip-lock/bin/pip freeze > requirements-dev.lock
rm -rf /tmp/snip-lock
.venv/bin/pip install -r requirements-dev.lock && .venv/bin/pytest
```

As written, every package moves to the newest version its list allows. To add one package and keep the rest as
they are, add `-c requirements-dev.lock` to both `pip install` lines. If pip then reports a conflict, the new package
needs a newer version of one already locked: leave `-c` out.

CI checks that the locks still match the lists. `pip install --no-index` may download nothing, so it fails if a
`.txt` file asks for a package its lock file didn't install, or for a version the lock doesn't have; the runtime
lock is checked in a venv of its own, as the Docker image installs it. `pip check` then confirms that no installed
package misses one it depends on.
