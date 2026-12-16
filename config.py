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
# Sessions (services/sessions.py): a signed-in browser stays signed in for SESSION_HOURS at most,
# and is signed out after SESSION_IDLE_MINUTES without a request.
SESSION_HOURS = int(os.getenv("SESSION_HOURS", "12"))
SESSION_IDLE_MINUTES = int(os.getenv("SESSION_IDLE_MINUTES", "30"))
BCRYPT_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", "12"))
# Also ask Have I Been Pwned whether a new password has leaked (only the first 5 characters of its
# SHA-1 hash leave the server: "k-anonymity"). Off by default; the built-in list is always checked.
PWNED_PASSWORDS_CHECK = os.getenv("PWNED_PASSWORDS_CHECK", "false").lower() == "true"

# Redis: rate limits, the short-link cache and the click queue. Postgres stays the source of truth.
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

# The public redirect (Phase 9, services/redirects.py). How a click is served:
#   redis    → the code's answer is cached in Redis; the click goes on a Redis queue and the worker saves it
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
