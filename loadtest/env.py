"""Runs a command against the THROWAWAY load-test setup, never your real data:

    database  snip_load   (same Postgres user and password as .env; only the database name changes)
    Redis     DB 14       (your app uses DB 0, the tests DB 15)
    API       :8001       (your own uvicorn stays on :8000)

    python loadtest/env.py MODE=postgres .venv/bin/uvicorn main:app --port 8001 …
    python loadtest/env.py MODE=redis    .venv/bin/python loadtest/load.py --users 10 --label run1

MODE=postgres  Module 2, as the PRD asks: REDIRECT_MODE=postgres and RATE_LIMIT_BACKEND=postgres (no Redis on
               the redirect path; the click INSERT happens inside the request)
MODE=redis     Modules 3 and 4: the limiter and the link cache in Redis, clicks on the Redis queue (start the
               worker too, to save them)
Any other KEY=value before the command is passed on as a setting. Nothing secret is printed.
"""

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent
env = dotenv_values(ROOT / ".env")
run = dict(os.environ)
for key in ("DATABASE_URL", "MIGRATIONS_DATABASE_URL"):
    if env.get(key):
        run[key] = make_url(env[key]).set(database="snip_load").render_as_string(hide_password=False)
run["REDIS_URL"] = urlunsplit(urlsplit(env.get("REDIS_URL") or "redis://127.0.0.1:6379/0")._replace(path="/14"))
run["SHORT_LINK_BASE_URL"] = "http://127.0.0.1:8001"
run["APP_BASE_URL"] = "http://localhost:3001"
run["TRUSTED_PROXIES"] = "127.0.0.1,::1"  # so the load script can say which visitor IP each request is from
run["LOG_LEVEL"] = "WARNING"  # no log line per request: we measure the redirect, not the terminal
run["PYTHONPATH"] = str(ROOT)

args = sys.argv[1:]
while args and "=" in args[0] and not args[0].startswith("/"):
    key, value = args.pop(0).split("=", 1)
    if key == "MODE":
        backend = "redis" if value == "redis" else "postgres"
        run["REDIRECT_MODE"] = run["RATE_LIMIT_BACKEND"] = run["LOAD_MODE"] = backend
    else:
        run[key] = value
assert "/snip_load" in run["DATABASE_URL"] and run["REDIS_URL"].endswith("/14"), "not pointed at the throwaway copy"
os.chdir(ROOT)
os.execvpe(args[0], args, run)
