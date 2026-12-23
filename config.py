"""Reads the settings from the .env file so the rest of the code can use them."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

# The app connects as snip_app: not a superuser, so row-level security applies (migration 0011).
DATABASE_URL = os.environ["DATABASE_URL"]
# Migrations (and backups) run as the tables' owner. Unset: the same as DATABASE_URL.
MIGRATIONS_DATABASE_URL = os.getenv("MIGRATIONS_DATABASE_URL") or DATABASE_URL
JWT_SECRET = os.environ["JWT_SECRET"]
# Sessions (services/auth/sessions.py): a signed-in browser stays signed in for SESSION_HOURS at most,
# and is signed out after SESSION_IDLE_MINUTES without a request.
SESSION_HOURS = int(os.getenv("SESSION_HOURS", "12"))
SESSION_IDLE_MINUTES = int(os.getenv("SESSION_IDLE_MINUTES", "30"))
BCRYPT_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", "12"))
# Also ask Have I Been Pwned whether a new password has leaked (only the first 5 characters of its
# SHA-1 hash leave the server: "k-anonymity"). Off by default; the built-in list is always checked.
PWNED_PASSWORDS_CHECK = os.getenv("PWNED_PASSWORDS_CHECK", "false").lower() == "true"

# Redis: rate limits and the short-link cache (clicks go through Kafka, below). Postgres stays the source of truth.
# Locally it runs with a password and listens on 127.0.0.1 only: redis://:PASSWORD@127.0.0.1:6379/0
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")

# Rate limits (services/rate_limit.py). Where the counters live:
#   redis    → INCR + EXPIRE in Redis (fast, the normal setting)
#   postgres → the rate_limits table, one UPSERT per check (the Module 2 load test: feel the contention)
RATE_LIMIT_BACKEND = os.getenv("RATE_LIMIT_BACKEND", "redis").strip().lower()
if RATE_LIMIT_BACKEND not in ("redis", "postgres"):
    raise RuntimeError("RATE_LIMIT_BACKEND must be 'redis' or 'postgres'")
# A check slower than this counts as failed: redirects then go ahead, sign-ins are refused (PRD FR-RL4).
RATE_LIMIT_TIMEOUT_MS = int(os.getenv("RATE_LIMIT_TIMEOUT_MS", "100"))
# Our own proxies (the Next.js frontend forwards /api/* from here). Only for requests from these addresses
# do we believe X-Forwarded-For; anyone else could write anything in it (PRD FR-RL2).
# Put Next.js behind a proxy that APPENDS the visitor's address (ngrok, nginx, Caddy): see client_ip().
TRUSTED_PROXIES = {ip.strip() for ip in os.getenv("TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if ip.strip()}

# Email (SMTP)
SMTP_HOST = os.getenv("SMTP_HOST", "localhost")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1025"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_STARTTLS = os.getenv("SMTP_STARTTLS", "false").lower() == "true"
SMTP_FROM = os.getenv("SMTP_FROM", "Snip <no-reply@snip.local>")
SMTP_TIMEOUT_SECONDS = float(os.getenv("SMTP_TIMEOUT_SECONDS", "10"))  # one send gives up after this (FR-EM1)

# Login code (OTP)
OTP_MINUTES = int(os.getenv("OTP_MINUTES", "10"))
OTP_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS", "5"))
OTP_RESEND_SECONDS = int(os.getenv("OTP_RESEND_SECONDS", "60"))

# Links: an admin's "reset password" link for someone in their company
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
RESET_LINK_MINUTES = int(os.getenv("RESET_LINK_MINUTES", "30"))
RESET_RESEND_SECONDS = int(os.getenv("RESET_RESEND_SECONDS", "60"))

# Short links (Phase 8). FastAPI answers them at the root of this address: SHORT_LINK_BASE_URL/<code>.
SHORT_LINK_BASE_URL = os.getenv("SHORT_LINK_BASE_URL", "http://localhost:8000").rstrip("/")
TRASH_DAYS = int(os.getenv("TRASH_DAYS", "30"))  # a deleted link can be restored this long, then it's erased

# The public redirect (Phase 9, services/links/redirects.py). How a click is served:
#   redis    → the code's answer is cached in Redis; the click goes to Kafka and the worker's click writer saves it
#   postgres → Module 2 on purpose: every click looks the code up in Postgres and INSERTs the click there,
#              before the 302. (Set RATE_LIMIT_BACKEND=postgres too, for all three Postgres calls per click.)
REDIRECT_MODE = os.getenv("REDIRECT_MODE", "redis").strip().lower()
if REDIRECT_MODE not in ("redis", "postgres"):
    raise RuntimeError("REDIRECT_MODE must be 'redis' or 'postgres'")
# A Redis cache or queue call slower than this counts as failed, and the redirect uses Postgres instead.
REDIS_TIMEOUT_MS = int(os.getenv("REDIS_TIMEOUT_MS", "100"))
# Connections to Redis per API process, and how long a request waits for a free one when all are busy
# (database/redis.py). Redis itself allows 10,000 clients by default.
REDIS_MAX_CONNECTIONS = int(os.getenv("REDIS_MAX_CONNECTIONS", "500"))
REDIS_POOL_WAIT_MS = int(os.getenv("REDIS_POOL_WAIT_MS", "100"))

# Module 4 (Phase 15+): the two message brokers. Who goes where:
#   Kafka     the click stream: many small events per second, kept in order per link, replayable
#   RabbitMQ  work for the background: emails, in-app notifications, the audit log, reports, delayed jobs
# Locally both listen on 127.0.0.1 only. RabbitMQ has its own user and the vhost "snip" (tests use "snip_test").
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://127.0.0.1:5672/snip")
KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")
# Put in front of every Kafka topic name, so the test run's topics never mix with the real ones.
KAFKA_TOPIC_PREFIX = os.getenv("KAFKA_TOPIC_PREFIX", "")
# How long a broker gets to answer (connect, declare, health check) before we call it unreachable.
BROKER_TIMEOUT_SECONDS = float(os.getenv("BROKER_TIMEOUT_SECONDS", "3"))
# Clicks on Kafka (Phase 16, services/links/clicks.py). The redirect waits at most KAFKA_SEND_TIMEOUT_MS for Kafka to
# confirm a click; slower or down, the click goes into this API process's buffer (CLICK_BUFFER_SIZE clicks), which
# is sent again every second. A full buffer drops the click and counts it as lost (PRD FR-MQ4).
KAFKA_SEND_TIMEOUT_MS = int(os.getenv("KAFKA_SEND_TIMEOUT_MS", "200"))
# 20,000 clicks take about 28 MB. At the lab's full load (about 1,600 clicks a second per API process) that's
# 12 s of Kafka being down; at 40 redirects a second over 4 processes, over 30 minutes. (It was 1,000: under
# full load that filled in under a second, Module 4 lab finding 4.)
CLICK_BUFFER_SIZE = int(os.getenv("CLICK_BUFFER_SIZE", "20000"))
# Kafka counts as down after an error, or after this many slow sends (no confirmation within KAFKA_SEND_TIMEOUT_MS)
# in a row: one slow confirmation now and then happens under load while Kafka is fine.
KAFKA_SLOW_SENDS_IN_A_ROW = int(os.getenv("KAFKA_SLOW_SENDS_IN_A_ROW", "3"))
# While Kafka is down, the redirect doesn't try it for this long (straight to the buffer): a broker that's down
# must not make every visitor wait. The buffer's resend tries it every second meanwhile; a failed resend starts
# this wait again, and the first one that gets through lets redirects back.
KAFKA_RETRY_SECONDS = float(os.getenv("KAFKA_RETRY_SECONDS", "5"))
# The click writer (in the worker) saves at most this many clicks per INSERT (PRD FR-MQ5: batches of 200).
CLICK_BATCH = int(os.getenv("CLICK_BATCH", "200"))
# processed_events rows (the "already done?" check) are kept this long, then the cleanup job deletes them.
# A message replayed after that would be done again, so keep it longer than any retry or replay window.
PROCESSED_EVENTS_DAYS = int(os.getenv("PROCESSED_EVENTS_DAYS", "30"))
# Emails (Phase 17): the worker takes EMAIL_PREFETCH at a time from email.send. 1 means a sign-in code queued
# behind 500 digests is the very next one sent (priorities only reorder what the worker hasn't taken yet).
EMAIL_PREFETCH = int(os.getenv("EMAIL_PREFETCH", "1"))
RABBIT_RETRY_SECONDS = float(os.getenv("RABBIT_RETRY_SECONDS", "30"))  # after RabbitMQ fails, emails skip it this long
# Idempotency-Key (Phase 18): a repeat of POST /links with the same key within this many hours gets the first answer.
IDEMPOTENCY_HOURS = int(os.getenv("IDEMPOTENCY_HOURS", "24"))
# Delayed jobs (Phase 19, services/messaging/delayed.py). Moving a link to Trash sends a message that waits this long in
# RabbitMQ, then erases the link (FR-DJ1). Normally TRASH_DAYS; the tests shorten it (AC22: "short TTL in test
# config"). RabbitMQ 4.4 accepts a wait of up to 10 years (tested; it refuses anything longer).
TRASH_ERASE_SECONDS = int(os.getenv("TRASH_ERASE_SECONDS", str(TRASH_DAYS * 24 * 3600)))
if not 1 <= TRASH_ERASE_SECONDS <= 10 * 365 * 24 * 3600:
    raise RuntimeError("TRASH_ERASE_SECONDS (TRASH_DAYS in seconds) must be between 1 second and 10 years")
# Safety net: if that message was never sent (RabbitMQ down at the time), the clean-up job erases the link this
# many hours after its 30 days instead. (Phase 20's outbox makes sure the message is always sent.)
TRASH_BACKSTOP_HOURS = int(os.getenv("TRASH_BACKSTOP_HOURS", "24"))
SHARE_REMINDER_HOURS = int(os.getenv("SHARE_REMINDER_HOURS", "24"))  # share.expiring: this long before a share ends (FR-DJ2)
INVITE_REMINDER_HOURS = int(os.getenv("INVITE_REMINDER_HOURS", "6"))  # invite.expiring: this long before an invite ends (FR-DJ3)
# The outbox (Phase 20, services/messaging/outbox.py): events are saved with the change they tell about, and the worker's
# relay sends them to RabbitMQ every OUTBOX_RELAY_SECONDS. Sent rows are kept OUTBOX_KEEP_DAYS, then deleted.
OUTBOX_RELAY_SECONDS = float(os.getenv("OUTBOX_RELAY_SECONDS", "0.5"))
OUTBOX_KEEP_DAYS = int(os.getenv("OUTBOX_KEEP_DAYS", "7"))
# Reports (Phase 21, services/admin/reports.py). Their files are kept in REPORTS_DIR (a folder here; a shared volume in
# Docker) and can be downloaded for REPORT_LINK_DAYS once ready; then the clean-up job deletes them, and the
# report's row after REPORTS_KEEP_DAYS. One person may have REPORTS_WAITING_MAX reports waiting or running at once.
REPORTS_DIR = Path(os.getenv("REPORTS_DIR", str(Path(__file__).parent / "report_files")))
REPORT_LINK_DAYS = int(os.getenv("REPORT_LINK_DAYS", "7"))
REPORTS_KEEP_DAYS = int(os.getenv("REPORTS_KEEP_DAYS", "30"))
REPORTS_WAITING_MAX = int(os.getenv("REPORTS_WAITING_MAX", "5"))
REPORT_MAX_DAYS = int(os.getenv("REPORT_MAX_DAYS", "366"))  # the most days one click report covers
REPORT_CSV_MAX_ROWS = int(os.getenv("REPORT_CSV_MAX_ROWS", "500000"))  # clicks (or links) in one CSV file
REPORT_SCHEDULE_SECONDS = float(os.getenv("REPORT_SCHEDULE_SECONDS", "60"))  # how often the scheduler looks for due ones
# System health (Phase 22, services/admin/system_health.py). The page shows every company's traffic together, so only the
# admins of the company that runs Snip see it and get its warnings: the company whose domain is OPS_COMPANY_DOMAIN
# (e.g. "acme.in"). Not set: nobody. RabbitMQ's numbers come from its management API, with RABBITMQ_URL's user
# (it needs the read-only "monitoring" tag); its address is RABBITMQ_URL's host on port 15672 unless set here.
OPS_COMPANY_DOMAIN = os.getenv("OPS_COMPANY_DOMAIN", "").strip().lower()
RABBITMQ_MANAGEMENT_URL = os.getenv("RABBITMQ_MANAGEMENT_URL", "").rstrip("/")
HEALTH_SAMPLE_SECONDS = float(os.getenv("HEALTH_SAMPLE_SECONDS", "10"))  # how often the worker samples every queue
HEALTH_HISTORY_MINUTES = int(os.getenv("HEALTH_HISTORY_MINUTES", "60"))  # samples kept, for the click-queue chart
HEALTH_GROWING_MINUTES = int(os.getenv("HEALTH_GROWING_MINUTES", "5"))  # FR-OPS2: "a queue depth growing for 5 minutes"
HEALTH_QUIET_MINUTES = int(os.getenv("HEALTH_QUIET_MINUTES", "60"))  # a warning that clears and comes back sooner isn't told again
# A header with the visitor's country (2 letters) that your proxy or CDN adds, e.g. CF-IPCountry on Cloudflare.
# Read only from TRUSTED_PROXIES. Empty: clicks are saved without a country.
COUNTRY_HEADER = os.getenv("COUNTRY_HEADER", "").strip()
# Connections the API keeps open to Postgres (PRD: a pool of 20). Request 21 waits for a free one.
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "20"))

# Invites (magic link that activates a new account)
INVITE_LINK_HOURS = int(os.getenv("INVITE_LINK_HOURS", "48"))
INVITE_RESEND_SECONDS = int(os.getenv("INVITE_RESEND_SECONDS", "60"))

# Sign in with Google (OpenID Connect). Both come from Google Cloud → Google Auth Platform → Clients.
# Left empty, the Google endpoints answer 503 GOOGLE_NOT_CONFIGURED.
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
# Where Google sends the browser back: the frontend page /login/google.
# It must be listed EXACTLY (https, host, path) under "Authorized redirect URIs" in Google Cloud.
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", f"{APP_BASE_URL}/login/google")
# Google's discovery document: the list of its endpoints and keys. Only change it to test with a fake Google.
GOOGLE_DISCOVERY_URL = os.getenv("GOOGLE_DISCOVERY_URL", "https://accounts.google.com/.well-known/openid-configuration")
# How long someone has to finish signing in at Google before they must start again.
GOOGLE_LOGIN_MINUTES = int(os.getenv("GOOGLE_LOGIN_MINUTES", "10"))

# Login with Snip (Snip as a sign-in provider for outside apps, managed in Snip Cloud)
# The issuer: Snip's public address for its OAuth/OIDC endpoints. It goes in every ID token ("iss")
# and apps check it exactly. Default: the public site + /api, because Next.js forwards /api to FastAPI.
OAUTH_ISSUER = os.getenv("OAUTH_ISSUER", f"{APP_BASE_URL}/api").rstrip("/")
# Snip's private signing key (RSA, PEM file). Made automatically on first use if missing.
# Keep it secret and out of git: whoever has it can sign ID tokens as Snip.
OAUTH_SIGNING_KEY_FILE = os.getenv("OAUTH_SIGNING_KEY_FILE", str(Path(__file__).parent / "keys" / "snip_signing_key.pem"))
# How long the one-time code handed back to the app works. It's swapped server to server, so 60 seconds is plenty.
OAUTH_CODE_SECONDS = int(os.getenv("OAUTH_CODE_SECONDS", "60"))
# How long an ID token from Login with Snip is valid. The app checks it once, at sign-in, then starts its own session.
OAUTH_ID_TOKEN_MINUTES = int(os.getenv("OAUTH_ID_TOKEN_MINUTES", "10"))
