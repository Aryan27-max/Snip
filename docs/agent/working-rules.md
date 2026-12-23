# Working rules

_Checked against commit `121692a` on 2026-12-23._

The owner's rules for working in this repository. They hold for every agent and every change, however small. If a
rule and a request seem to clash, ask the owner. The [guardrails](guardrails/README.md) list what must never be
broken in the code itself.

## The owner decides

- Work in small steps, one phase at a time, and report in plain words what you did and what you checked.
- Ask first before anything that is hard to undo: deleting data, dropping or rewriting tables, stopping a service,
  changing anything outside this repository, downloading or installing anything.
- "It compiles" is not done. Check that the change works: the tests, the page in a browser, the API's answer,
  `/health`.

## Git

- **Commit only when the owner asks, and never push.** The owner pushes.
- **No AI attribution** in commits or pull requests: no `Co-Authored-By` line for an AI tool, no "Generated with"
  line. The owner is the author.
- **Stage files by name** (`git add routes/links/links.py docs/agent/api.md`), never `git add .` or `git add -A`.
- **Never commit** `.env` or `xyz/.env.local`, `keys/`, `backups/`, `report_files/`, `doc/`, `CLAUDE.md`,
  `.claude/` or `graphify-out/`. `.gitignore` keeps them out; staging by name keeps out everything else.
- Commit messages follow the history's style: `type(scope): what changed`, such as `feat(api): …`,
  `fix(clicks): …`, `perf(loadtest): …`, `test: …`, `docs: …`, `refactor: …`, `build(docker): …`. The body says why.
- Never rewrite history that was pushed: no force-push, no amending a pushed commit.

## Secrets and privacy

- **Never print a secret**: `.env` values, the signing key, passwords, tokens, codes, cookies. Show setting
  names, not values. In a script, keep a connection URL in a variable and never print it; when you must show one, use
  `make_url(url).render_as_string(hide_password=True)`.
- Don't write test passwords or tokens into chat, docs or commit messages.
- Docs and commits hold no personal details (real people's names or email addresses) and no text copied from the
  PRD. Cite its IDs (`FR-R5`, `AC14`) and say it in your own words.
- Keep the code's own habits: store only hashes of session secrets, emailed links and codes; never log query
  strings; codes and links travel sealed in RabbitMQ messages.

## The database

- **The app connects as `snip_app`** (`DATABASE_URL`): not a superuser and without `BYPASSRLS`, so row-level
  security applies to every query. Never point `DATABASE_URL` at the owner role, never give `snip_app` more
  rights, and never turn row-level security off. `/health` says `row_level_security: on (as snip_app)`; `OFF` is a
  bug.
- **Migrations and backups run as the tables' owner** (`MIGRATIONS_DATABASE_URL`).
- **Never edit, delete, reorder or squash a migration** in `alembic/versions/`: add a new one. The owner keeps all 21
  on purpose, to show how the database grew.
- **Back up before any change that could lose data** (a migration, a data fix, a restore). From the repository root
  (the password is never printed; put what you're about to do in place of `CHANGE`, such as `0022`):

  ```bash
  .venv/bin/python - <<'EOF'
  import subprocess, time
  import config
  from sqlalchemy.engine import make_url
  url = make_url(config.MIGRATIONS_DATABASE_URL).set(drivername="postgresql")
  path = f"backups/{url.database}-before-CHANGE-{time.strftime('%Y%m%d-%H%M%S')}.dump"
  subprocess.run(["pg_dump", "-Fc", "-f", path, url.render_as_string(hide_password=False)], check=True)
  print("Saved", path)
  EOF
  ```

  Restoring with `pg_restore` replaces data: ask the owner first.
- **`audit_log` is append-only.** Never delete or change its rows. `snip_app` has no right to, and must not be given
  one.
- **The development database (the one `DATABASE_URL` names) holds the owner's data.** Experiments go elsewhere: the
  tests make their own database on every run, the load lab uses `snip_load`, and a manual experiment gets a throwaway
  database that is dropped afterwards.

## Running things

- Python is `.venv/bin/python` (and `.venv/bin/pytest`, `.venv/bin/alembic`): Python 3.14. The system `python3`
  is too old for this code.
- Postgres, Redis, RabbitMQ, Kafka and Mailpit are the owner's services. Don't stop, restart, reconfigure or empty
  them unless asked.
- **Stop only the processes you started**, by their process id. The owner may have their own API, worker and web
  app running.
- Run your own experiments on other ports: for example the API on 8100
  (`.venv/bin/uvicorn main:app --port 8100 --no-proxy-headers`) and the web app on 3100
  (`API_URL=http://127.0.0.1:8100 npm run dev -- -p 3100`). Port 8001 belongs to the load lab.
- If your setup has the local code graph (`graphify-out/`), run `graphify update .` after changing code.

## Tests

- **Before you call a change done, run every backend test**: `.venv/bin/pytest` (about 5 minutes). They must all
  pass. For frontend changes also run `cd frontend && npm run lint`; for XYZ changes, `cd xyz && npm test`.
- The tests need Postgres, Redis, RabbitMQ (with the vhost `snip_test`) and Kafka running.
- They never touch real data: each run makes its own database `snip_test_<random>` and drops it at the end, and uses
  Redis database 15, the vhost `snip_test`, Kafka topics named `snip-test-…`, its own `JWT_SECRET` and signing
  key. Emails go nowhere.
- **Never run the tests while a load-lab drill or any other throwaway stack is running.** They share the vhost
  `snip_test`, so a throwaway worker would take the tests' messages and the tests would fail. Check first:

  ```bash
  ps -axo pid,command | grep -E "loadtest/|drills\.py|python -m worker|uvicorn" | grep -v grep
  ```

  The owner's own API on port 8000 and their worker (vhost `snip`) are harmless. Anything from `loadtest/`, or an
  API or worker on another port that you didn't start: wait, or ask the owner.
- `pytest.ini` already adds `-q`; another `-q` hides the pass count. If you pipe pytest's output, keep its exit code.
- The Playwright tests need a production build of the web app ([`testing.md`](testing.md)).

## Code

- Plain words everywhere: comments, docstrings, error messages, docs. Short sentences.
- A new file starts with a docstring: what it does, why, and the PRD IDs it follows. Comments explain why, not what.
- Follow the layers and conventions in [`codebase.md`](codebase.md). Keep `MATRIX` and
  `frontend/src/lib/permissions.ts` equal.
- Read settings only through `config.py`, and add each new one to `.env.example` too.
- Lines are mostly within 120 characters: keep new ones there.
- Every change in behaviour gets a test, in the area folder of what it tests. A bug fix gets a test that failed
  before the fix.
- This Next.js (16) differs from older ones: read the guide in `frontend/node_modules/next/dist/docs/` before
  writing frontend code. Every API call goes through `api()` in `frontend/src/lib/api.ts`.

## Docs

- When you change behaviour, update the matching page in `docs/agent/` in the same change, and update its
  "Checked against commit" line.
- If people would notice the change, update `docs/human/` too. Keep `README.md` short.
- Facts in the docs come from the code, the database or the OpenAPI document, never from memory.
- Mermaid diagrams stay small (top-to-bottom, short labels), and you check that they render.

## Before you say it's done

1. The tests pass, plus the lint and the XYZ tests if you touched those apps.
2. You checked the behaviour itself: the page, the API's answer, `/health`.
3. The docs pages match the code.
4. `git status` shows only the files you meant to change, and the diff holds no secrets, debug prints or personal
   details.
5. You told the owner what changed, what you checked and what is left. Commit only if asked.
