"""Reads the settings from the .env file so the rest of the code can use them."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

DATABASE_URL = os.environ["DATABASE_URL"]
JWT_SECRET = os.environ["JWT_SECRET"]
TOKEN_MINUTES = int(os.getenv("TOKEN_MINUTES", "2"))
BCRYPT_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", "12"))

# Email (SMTP)
SMTP_HOST = os.getenv("SMTP_HOST", "localhost")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1025"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_STARTTLS = os.getenv("SMTP_STARTTLS", "false").lower() == "true"
SMTP_FROM = os.getenv("SMTP_FROM", "Snip <no-reply@snip.local>")

# Login code (OTP)
OTP_MINUTES = int(os.getenv("OTP_MINUTES", "5"))
OTP_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS", "5"))
OTP_RESEND_SECONDS = int(os.getenv("OTP_RESEND_SECONDS", "60"))

# Forgot password (magic link)
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
RESET_LINK_MINUTES = int(os.getenv("RESET_LINK_MINUTES", "15"))
RESET_RESEND_SECONDS = int(os.getenv("RESET_RESEND_SECONDS", "60"))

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
# How long the Snip session cookie (snip_session) lasts after signing in on the authorize page.
# While it's valid, "Login with Snip" on any app skips the password and the emailed code.
OAUTH_SESSION_MINUTES = int(os.getenv("OAUTH_SESSION_MINUTES", "60"))
# How long the one-time code handed back to the app works. It's swapped server to server, so 60 seconds is plenty.
OAUTH_CODE_SECONDS = int(os.getenv("OAUTH_CODE_SECONDS", "60"))
# How long an ID token from Login with Snip is valid. The app checks it once, at sign-in, then starts its own session.
OAUTH_ID_TOKEN_MINUTES = int(os.getenv("OAUTH_ID_TOKEN_MINUTES", "10"))
