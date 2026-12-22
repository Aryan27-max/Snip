"""Runs a command against the THROWAWAY load-test setup, never your real data:

    database  snip_load   (same Postgres user and password as .env; only the database name changes)
    Redis     DB 14       (your app uses DB 0, the tests DB 15)
    Kafka     the lab's own broker on :19092 (loadtest/lab.py), topic snip-load-clicks, group snip-load-click-writer
    RabbitMQ  vhost snip_test   (the app uses snip; never run the tests while the lab runs: they share it)
    email     the lab's own Mailpit, SMTP :11025, page http://127.0.0.1:18025 (yours stays on :1025)
    API       :8001       (your own uvicorn stays on :8000)

Start the lab's pieces first: python loadtest/lab.py up

    python loadtest/env.py MODE=postgres .venv/bin/uvicorn main:app --port 8001 …
    python loadtest/env.py MODE=redis    .venv/bin/python loadtest/load.py --users 10 --label run1

MODE=postgres  Module 2, as the PRD asks: REDIRECT_MODE=postgres and RATE_LIMIT_BACKEND=postgres (no Redis on
               the redirect path; the click INSERT happens inside the request)
MODE=redis     Modules 3 and 4: the limiter and the link cache in Redis, clicks through Kafka (start the
               worker too, to save them; the API and the worker create the topic)
SWITCHED=1     the Module 4 drills: the app reaches Postgres and RabbitMQ through the lab's cut-off switches
               (:55432 and :55672, loadtest/switch.py), so a drill can cut them. The monitor and the drills'
               own checks still connect directly.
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
# Same RabbitMQ server and user as .env, but the tests' vhost: the lab's queues never mix with your app's.
run["RABBITMQ_URL"] = urlsplit(env.get("RABBITMQ_URL") or "amqp://127.0.0.1:5672/snip")._replace(path="/snip_test").geturl()
run["KAFKA_BOOTSTRAP_SERVERS"] = "127.0.0.1:19092"  # the lab's own Kafka (loadtest/lab.py), not yours on :9092
run.update(SMTP_HOST="127.0.0.1", SMTP_PORT="11025", SMTP_USER="", SMTP_PASSWORD="", SMTP_STARTTLS="false")  # lab Mailpit
run["SHORT_LINK_BASE_URL"] = "http://127.0.0.1:8001"
run["APP_BASE_URL"] = "http://localhost:3001"
run["KAFKA_TOPIC_PREFIX"] = "snip-load-"  # its own Kafka topic and consumer group
run["TRUSTED_PROXIES"] = "127.0.0.1,::1"  # so the load script can say which visitor IP each request is from
run["LOG_LEVEL"] = "WARNING"  # no log line per request: we measure the redirect, not the terminal
run["PYTHONPATH"] = str(ROOT)

args = sys.argv[1:]
while args and "=" in args[0] and not args[0].startswith("/"):
    key, value = args.pop(0).split("=", 1)
    if key == "MODE":
        backend = "redis" if value == "redis" else "postgres"
        run["REDIRECT_MODE"] = run["RATE_LIMIT_BACKEND"] = run["LOAD_MODE"] = backend
    elif key == "SWITCHED" and value == "1":
        # Only the app's own connections go through the switches; MIGRATIONS_DATABASE_URL (the monitor's) stays direct.
        run["DATABASE_URL"] = make_url(run["DATABASE_URL"]).set(host="127.0.0.1", port=55432).render_as_string(hide_password=False)
        rabbit = urlsplit(run["RABBITMQ_URL"])
        login = rabbit.netloc.rsplit("@", 1)[0] + "@" if "@" in rabbit.netloc else ""
        run["RABBITMQ_URL"] = rabbit._replace(netloc=f"{login}127.0.0.1:55672").geturl()
    else:
        run[key] = value
assert "/snip_load" in run["DATABASE_URL"] and run["REDIS_URL"].endswith("/14"), "not pointed at the throwaway copy"
assert run["RABBITMQ_URL"].endswith("/snip_test") and run["SMTP_PORT"] == "11025", "not pointed at the lab's broker and mail"
os.chdir(ROOT)
os.execvpe(args[0], args, run)
