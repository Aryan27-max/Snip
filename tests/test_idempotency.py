"""Phase 18: Idempotency-Key on POST /links (PRD FR-ID2, AC23).

  AC23  the same Idempotency-Key on POST /links twice returns the same link and creates one row

The world: company 1 (1 Riya admin, 2 Meera coordinator, 3 Dev member) and company 2 (4 Olga admin), seeded by
tests/helpers.py; Meera's workspace 1 has Dev as a member.
"""

import asyncio
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import config
from helpers import api, as_app, as_user, one, sql
from services import idempotency

RIYA, MEERA, DEV, OLGA = 1, 2, 3, 4
KEY = "6f1c2a9e-3b7d-4e1f-9a2b-1c3d5e7f9a0b"


@pytest.fixture(autouse=True)
def world():
    response = api().post("/workspaces", headers=as_user(MEERA), json={"name": "Diwali", "members": [{"user_id": DEV, "role": "member"}]})
    assert response.status_code == 201, response.text


def make(key: str | None = KEY, as_who: int = DEV, destination: str = "https://acme.in/sale", **extra):
    headers = as_user(as_who)
    if key is not None:
        headers["Idempotency-Key"] = key
    return api().post("/links", headers=headers, json={"workspace_id": 1, "destination": destination, **extra})


def links() -> int:
    return one("SELECT count(*) FROM links")


# ---------- AC23 ----------


def test_ac23_the_same_key_twice_returns_the_same_link_and_creates_one_row():
    first, second = make(), make()
    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json() == second.json()  # the same link, byte for byte the first answer
    assert links() == 1
    assert "Idempotent-Replayed" not in first.headers and second.headers["Idempotent-Replayed"] == "true"
    assert one("SELECT count(*) FROM link_events WHERE action = 'created'") == 1  # nothing else happened twice either


def test_without_a_key_every_request_makes_a_link():
    assert make(None).status_code == make(None).status_code == 201
    assert links() == 2


def test_a_new_key_makes_a_new_link():
    assert make(str(uuid.uuid4())).json()["id"] != make(str(uuid.uuid4())).json()["id"]
    assert links() == 2


def test_the_same_key_with_a_different_body_is_refused():
    assert make().status_code == 201
    reused = make(destination="https://acme.in/other")
    assert (reused.status_code, reused.json()["error"]) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert links() == 1


def test_the_same_body_spaced_or_ordered_differently_still_counts_as_the_same_request():
    headers = {**as_user(DEV), "Idempotency-Key": KEY, "Content-Type": "application/json"}
    one_way = '{"workspace_id": 1, "destination": "https://acme.in/sale"}'
    other_way = '{ "destination":"https://acme.in/sale",   "workspace_id":1 }'
    assert api().post("/links", headers=headers, content=one_way).status_code == 201
    again = api().post("/links", headers=headers, content=other_way)
    assert again.status_code == 201 and again.headers["Idempotent-Replayed"] == "true"
    assert links() == 1


@pytest.mark.parametrize("bad", ["", "has space", "x" * 256])
def test_a_badly_shaped_key_is_refused(bad):
    response = api().post("/links", headers={**as_user(DEV), "Idempotency-Key": bad},
                          json={"workspace_id": 1, "destination": "https://acme.in/sale"})
    assert (response.status_code, response.json()["error"]) == (400, "IDEMPOTENCY_KEY_INVALID")
    assert links() == 0


def test_a_request_that_fails_leaves_no_key_so_the_client_can_try_again():
    refused = make(alias="no")  # members can't have 2-letter aliases
    assert refused.status_code == 403
    assert one("SELECT count(*) FROM idempotency_keys") == 0
    assert make(alias="diwali-sale").status_code == 201  # the same key, now a good request: a link


def test_keys_are_per_person():
    """Meera using the same key as Dev gets her own link, never Dev's response."""
    dev, meera = make(as_who=DEV), make(as_who=MEERA)
    assert dev.json()["id"] != meera.json()["id"] and "Idempotent-Replayed" not in meera.headers
    assert links() == 2


def test_after_24_hours_the_key_works_as_a_new_one():
    first = make().json()
    sql("UPDATE idempotency_keys SET created_at = now() - interval '25 hours', expires_at = now() - interval '1 hour'")
    later = make()
    assert later.status_code == 201 and "Idempotent-Replayed" not in later.headers
    assert later.json()["id"] != first["id"] and links() == 2


def test_two_requests_with_the_same_key_at_the_same_moment_make_one_link():
    results = []
    barrier = threading.Barrier(5)

    def send():
        barrier.wait()
        results.append(make())

    threads = [threading.Thread(target=send) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.status_code for r in results) == [201] * 5
    assert len({r.json()["id"] for r in results}) == 1  # all five got the same link
    assert sum(r.headers.get("Idempotent-Replayed") == "true" for r in results) == 4
    assert links() == 1


# ---------- the table by itself ----------


def test_people_see_only_their_own_keys_and_the_cleanup_job_removes_expired_ones():
    make(as_who=DEV)
    make(as_who=MEERA)
    assert as_app("SELECT user_id FROM idempotency_keys", company=1, user=DEV, role="member") == [(DEV,)]
    assert as_app("SELECT count(*) FROM idempotency_keys", company=1, user=RIYA, role="admin") == [(0,)]  # private, even to admins
    assert as_app("SELECT count(*) FROM idempotency_keys", company=2, user=OLGA, role="admin") == [(0,)]

    sql("UPDATE idempotency_keys SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day' WHERE user_id = :u", u=DEV)
    from services.cleanup import remove_expired
    counts = asyncio.run(remove_expired())
    assert counts["idempotency_keys"] == 1
    assert [r[0] for r in sql("SELECT user_id FROM idempotency_keys")] == [MEERA]


def test_the_request_hash_ignores_spacing_and_order():
    from routes.links.links import LinkIn
    a = LinkIn.model_validate({"workspace_id": 1, "destination": "https://acme.in/sale", "tags": ["a"]})
    b = LinkIn.model_validate({"tags": ["a"], "destination": "https://acme.in/sale", "workspace_id": 1})
    assert idempotency.request_hash(a) == idempotency.request_hash(b)
    assert len(idempotency.request_hash(a)) == 64
