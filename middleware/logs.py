"""Logging: one place that decides how log lines look.

Every module gets its own logger, so you can see where a line came from:

    from middleware.logs import get_logger
    log = get_logger(__name__)          # e.g. "snip.routes.auth"
    log.info("...")   log.warning("...")   log.error("...")   log.exception("...")  # adds the traceback

A line looks like:
    2026-12-12 14:03:51 | WARNING | snip.errors | 401 WRONG_PASSWORD on POST /auth/login: The password is incorrect.

Levels used here:
    INFO     every request (method, path, status, time) and expected 4xx answers
    WARNING  things to look at: a refused email, a duplicate save, a bad token
    ERROR    the database or mail server is down, Google is unreachable
    ERROR + traceback (log.exception)  a bug: something we didn't expect

Set LOG_LEVEL=DEBUG / INFO / WARNING in .env (default INFO).
Never log passwords, codes, tokens or secrets: only who, what and why.
"""

import logging
import os

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"


def setup_logging() -> None:
    """Called once, when the app starts (main.py)."""
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=level if level in logging.getLevelNamesMapping() else "INFO",
                        format=_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
    # SQLAlchemy and httpx are chatty; only their warnings are interesting.
    for noisy in ("sqlalchemy.engine", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """A logger named after the module: 'routes.auth.auth' → 'snip.routes.auth.auth'."""
    return logging.getLogger(f"snip.{name}")
