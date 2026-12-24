# Snip, for agents

Start here. These pages explain the whole project, so that an AI coding agent (or a person) can understand it and
change it without breaking it. Facts come from the code, not from memory, and each page names the commit it was
checked against. If a page and the code disagree, the code is right: fix the page in the same change.

_Checked against commit `121692a` on 2026-12-23._

## Read these first, in this order

1. [`working-rules.md`](working-rules.md): how to work in this repository: git, secrets, the database, tests and
   docs. **Read it before you change anything.**
2. [`guardrails/`](guardrails/README.md): what must never be broken, and why.
3. [`overview.md`](overview.md): what Snip is, who uses it, what it does, and where the project stands.
4. [`architecture.md`](architecture.md): the processes, the layers, and how a request, a click and a background job
   travel through them.
5. [`codebase.md`](codebase.md): every folder and file, the conventions, and where to find things.

Then read the page for the part you are changing (the list at the end).

## Quick facts

| | |
|---|---|
| What it is | A link shortener for companies: short links, QR codes, click analytics, team sign-in with four roles, and "Login with Snip", an OpenID Connect provider for other apps |
| Backend | Python 3.14, FastAPI, async SQLAlchemy 2 on asyncpg, Alembic for migrations |
| Frontend | Next.js 16 (App Router), React 19, Tailwind CSS 4, three.js; `xyz/` is a second Next.js app that uses Login with Snip |
| Data | Postgres 18 is the source of truth, under row-level security. Redis caches links and counts rate limits. Kafka carries clicks. RabbitMQ carries all other background work |
| Processes | API on `:8000`, worker (no port), web app on `:3000`, XYZ on `:3002`, Mailpit (development email) on `:8025` |
| API | 99 routes: 98 in the OpenAPI docs at `http://127.0.0.1:8000/docs`, plus the public redirect `GET /{code}`, which is left out of them |
| Database | 28 tables plus `alembic_version`; 22 migrations (`0001` to `0022`); row-level security on 26 tables, 73 policies |
| Tests | 774 backend tests (pytest, about 5 minutes), Playwright browser tests in `e2e/`, unit tests in `xyz/tests/` |
| CI | GitHub Actions (`.github/workflows/ci.yml`), on every push to `main` and every pull request: the backend tests against real Postgres, Redis, RabbitMQ and Kafka, and the web app's lint and build. Python packages are pinned in `requirements.lock` and `requirements-dev.lock` |
| Status | All 24 acceptance criteria (AC1 to AC24) are met and tested. Load test: 6,530 requests a second, p95 221 ms, 0 of 1,945,601 clicks lost |
| Built | 2026-12-11 to 2026-12-23: a sign-in service first, then Phases 0 to 26 ([`history.md`](history.md)) |

## Commands

Run them from the repository root. Python is always `.venv/bin/python` (3.14, as in the Docker image): the
system `python3` is older and can't parse this code.

```bash
.venv/bin/pip install -r requirements-dev.lock           # the pinned packages, into .venv (testing.md, "The lock files")
.venv/bin/pytest                                         # every backend test (needs Postgres, Redis, RabbitMQ, Kafka)
.venv/bin/pytest tests/links -x                          # one area; stop at the first failure
.venv/bin/uvicorn main:app --reload --no-proxy-headers   # the API on http://127.0.0.1:8000
.venv/bin/python -m worker                               # the background worker (Ctrl+C stops it cleanly)
.venv/bin/alembic upgrade head                           # apply new migrations (as the tables' owner)
curl -s http://127.0.0.1:8000/health                     # is everything up? (architecture.md explains each field)
```

```bash
cd frontend && npm run dev     # the web app on http://localhost:3000; /api/* goes to the API
cd frontend && npm run lint    # ESLint
cd xyz && npm run dev          # the example app on http://localhost:3002
cd xyz && npm test             # its unit tests (Node's own test runner)
cd e2e && npm test             # Playwright, against a running stack (testing.md)
docker compose up --build      # the whole stack in containers, ports bound to 127.0.0.1
```

`--no-proxy-headers` stops uvicorn from rewriting the client address: the app reads `X-Forwarded-For` itself, and
only from the proxies in `TRUSTED_PROXIES` (`client_ip()` in `services/rate_limit.py`).

## Every page

Pages without a link are not written yet; the phase that writes them is given.

| Page | What it covers | |
|---|---|---|
| [`working-rules.md`](working-rules.md) | Git, secrets, the database, running things, tests, code style, docs | ✅ |
| [`overview.md`](overview.md) | The product, the roles, the features, the requirement IDs, the status | ✅ |
| [`architecture.md`](architecture.md) | Processes, layers, a request, the redirect, clicks, background work, outages | ✅ |
| [`codebase.md`](codebase.md) | Every folder and file, conventions, where to find things | ✅ |
| [`database.md`](database.md) | Every table, column, key, index, check, function and row-level security policy | ✅ |
| [`migrations.md`](migrations.md) | The 22 migrations, what each changed, how to add one safely | ✅ |
| [`messaging.md`](messaging.md) | Kafka and RabbitMQ: the topic, exchanges, queues, retries, delays, every event type | ✅ |
| [`redis.md`](redis.md) | Every Redis key, the link cache, the rate limiter, what happens when Redis is down | ✅ |
| [`api.md`](api.md) | Every route: who may call it, what it takes and returns, its errors | ✅ |
| [`config.md`](config.md) | Every setting in `config.py` and `.env.example`, and the web app's, XYZ's and Docker's | ✅ |
| [`security.md`](security.md) | Passwords, codes, sessions, CSRF, row-level security, Login with Snip, secrets | ✅ |
| [`frontend.md`](frontend.md) | The web app's pages, components, API client and permission table | ✅ |
| [`xyz.md`](xyz.md) | The example app and how it checks Snip's ID tokens | ✅ |
| [`worker.md`](worker.md) | Every job and consumer in the worker | ✅ |
| [`testing.md`](testing.md) | How the tests isolate themselves, the helpers, the e2e and XYZ tests, CI and the lock files | ✅ |
| [`load-lab.md`](load-lab.md) | The load tests and failure drills, and their throwaway setup | ✅ |
| [`history.md`](history.md) | How the project grew, phase by phase | ✅ |
| [`decisions.md`](decisions.md) | Why things are the way they are, and where we differ from the PRD | ✅ |
| [`known-limits.md`](known-limits.md) | What doesn't work yet, or only up to a point | ✅ |
| [`playbooks.md`](playbooks.md) | Step-by-step recipes: add a route, a permission, a table, an event, a job, an email, a page, a setting | ✅ |
| [`guardrails/`](guardrails/README.md) | What must never be broken: 38 rules, each with why, the safe way and its test | ✅ |
