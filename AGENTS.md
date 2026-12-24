# AGENTS.md

Snip is a link shortener for companies: short links, QR codes, click analytics, team sign-in with roles, and
"Login with Snip" (an OpenID Connect provider). The API and the worker are Python (FastAPI); the web app is
Next.js; the data lives in Postgres, Redis, Kafka and RabbitMQ.

**Read [`docs/agent/README.md`](docs/agent/README.md) first.** It gives the reading order and links to everything
else. Never break a rule in [`docs/agent/guardrails/`](docs/agent/guardrails/README.md).

## Commands

```bash
.venv/bin/pip install -r requirements-dev.lock           # the pinned Python packages, into .venv
.venv/bin/pytest                                         # backend tests (Postgres, Redis, RabbitMQ, Kafka running)
.venv/bin/uvicorn main:app --reload --no-proxy-headers   # API on :8000
.venv/bin/python -m worker                               # background worker
cd frontend && npm run dev                               # web app on :3000
```

Use `.venv/bin/python`: Python 3.14, as in the Docker image. An older system `python3` can't run this code.

## Rules that matter most

1. Commit only when the owner asks, and never push. No AI co-author or "generated with" lines in commits or PRs.
2. Stage files by name, never `git add .`. Never commit `.env`, `keys/`, `backups/`, `report_files/` or `doc/`.
3. Never print or commit a secret: `.env` values, keys, tokens, passwords.
4. Never edit or delete a migration in `alembic/versions/`: add a new one.
5. The app connects to Postgres as `snip_app`, under row-level security. Never bypass it.
6. Never run the tests while a load-lab drill runs: both use the RabbitMQ vhost `snip_test`.
7. When you change behaviour, update the matching page in `docs/agent/` in the same change.
