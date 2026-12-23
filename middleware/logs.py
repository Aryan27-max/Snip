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
import time

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"


class QuietRepeats(logging.Filter):
    """Lets each kind of aiokafka line through once a minute, and says how many like it were hidden meanwhile.

    While Kafka is down, aiokafka logs every reconnect attempt: in the Module 4 lab's 60 s Kafka outage, the 4
    API processes wrote 1.6 million "Unable connect to node" lines, 142 MB in under 3 minutes (finding 6). One
    a minute still says Kafka is unreachable, and our own lines say what happened to the clicks. A "kind" is the
    line before its values are filled in, so "Unable connect to node with id %s: %s" is one kind whatever node.
    Lines that aren't aiokafka's always pass."""

    def __init__(self, seconds: float = 60, clock=time.monotonic) -> None:
        super().__init__()
        self.seconds, self.clock = seconds, clock
        self.last: dict[tuple, float] = {}  # kind → when one last went through
        self.hidden: dict[tuple, int] = {}  # kind → how many were held back since

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.name.startswith("aiokafka"):
            return True
        kind, now = (record.name, record.levelno, str(record.msg)), self.clock()
        if kind in self.last and now - self.last[kind] < self.seconds:
            self.hidden[kind] = self.hidden.get(kind, 0) + 1
            return False
        self.last[kind] = now
        if hidden := self.hidden.pop(kind, 0):
            record.msg = f"{record.msg} ({hidden} more like this in the last {self.seconds:g} s, not shown)"
        return True


def setup_logging() -> None:
    """Called once, when the app or the worker starts (main.py, worker.py)."""
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=level if level in logging.getLevelNamesMapping() else "INFO",
                        format=_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
    # SQLAlchemy and httpx are chatty; only their warnings are interesting.
    for noisy in ("sqlalchemy.engine", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # On the handler, not the "aiokafka" logger: a logger's filter doesn't see its children's lines
    # (aiokafka.conn, aiokafka.client …), a handler's sees every line it writes.
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, QuietRepeats) for f in handler.filters):
            handler.addFilter(QuietRepeats())


def get_logger(name: str) -> logging.Logger:
    """A logger named after the module: 'routes.auth.auth' → 'snip.routes.auth.auth'."""
    return logging.getLogger(f"snip.{name}")
