"""The one shape every message has, on Kafka and on RabbitMQ (PRD FR-MQ2).

    {
      "event_id":    "01JFQ3Z8K2V7X9...",   a ULID: unique, and sorts by time (the first 10 characters are the time)
      "type":        "link.shared",        what happened: lowercase words joined by dots
      "company_id":  4,                    whose event it is (row-level security: the consumer acts inside it)
      "occurred_at": "2026-12-22T06:30:00.123+00:00",
      "payload":     {...}                 the details; what goes in depends on the type
    }

Why the event_id matters: brokers deliver AT LEAST once, so the same message can arrive twice (a consumer
crashed before its ack, a retry, a replay). The producer makes the id once, and every copy carries the same id;
the consumer remembers which ids it has done (processed_events, services/messaging/processed_events.py) and skips the
second copy. "At-least-once delivery, exactly-once effect."

Use it:
    event = new_event("link.shared", company_id=4, payload={"link_id": 12, "user_id": 7})
    body = event.to_bytes()            # what goes on the wire
    same = Event.from_bytes(body)      # a consumer reading it back (raises BadEvent if it isn't one)
"""

import hashlib
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from ulid import ULID


class BadEvent(ValueError):
    """The bytes aren't a valid event: not JSON, a field missing or wrong. Retrying won't fix it."""


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)  # unknown fields are refused; an event never changes

    event_id: str = Field(min_length=26, max_length=26)
    # e.g. "click.recorded", "user.invited", "password.reset_requested"
    type: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$", max_length=100)
    company_id: int = Field(gt=0)
    occurred_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_id")
    @classmethod
    def _is_ulid(cls, value: str) -> str:
        try:
            return str(ULID.from_str(value))  # also normalises it to upper case
        except ValueError as exc:
            raise ValueError("event_id must be a ULID") from exc

    @field_validator("occurred_at")
    @classmethod
    def _has_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("occurred_at must include a time zone")
        return value.astimezone(timezone.utc)

    def to_bytes(self) -> bytes:
        return self.model_dump_json().encode()

    @classmethod
    def from_bytes(cls, body: bytes) -> "Event":
        try:
            return cls.model_validate_json(body)
        except ValidationError as exc:
            raise BadEvent(f"not a valid event: {exc.error_count()} problem(s), first: {exc.errors()[0]['msg']}") from exc


def derived_id(event_id: str, purpose: str) -> str:
    """A second ULID that always comes out the same for the same event and purpose, e.g. the email a notification
    sends: (event 01JF..., "email:7") gives the same id every time. Handling an event twice therefore makes
    the same email twice, and the email worker sends one event_id only once. It keeps the event's time part."""
    digest = hashlib.sha256(f"{event_id}:{purpose}".encode()).digest()
    return str(ULID.from_bytes(ULID.from_str(event_id).bytes[:6] + digest[:10]))


def new_event(type: str, company_id: int, payload: dict[str, Any] | None = None) -> Event:
    """A new event with a fresh ULID and the time now. Make it ONCE; a retry sends the same event again."""
    return Event(event_id=str(ULID()), type=type, company_id=company_id,
                 occurred_at=datetime.now(timezone.utc), payload=payload or {})
