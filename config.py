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
SMTP_FROM = os.getenv("SMTP_FROM", "Alpha Auth <no-reply@alpha-auth.local>")

# Login code (OTP)
OTP_MINUTES = int(os.getenv("OTP_MINUTES", "5"))
OTP_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS", "5"))
OTP_RESEND_SECONDS = int(os.getenv("OTP_RESEND_SECONDS", "60"))

# Forgot password (magic link)
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
RESET_LINK_MINUTES = int(os.getenv("RESET_LINK_MINUTES", "15"))
RESET_RESEND_SECONDS = int(os.getenv("RESET_RESEND_SECONDS", "60"))
