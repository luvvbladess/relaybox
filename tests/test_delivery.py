import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

from relaybox.api import create_app
from relaybox.config import Endpoint, Settings
from relaybox.db import Base, Delivery, open_database
from relaybox.worker import claim, finish, process_one, signature


@pytest.fixture
def service(tmp_path):
    url = os.getenv("TEST_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    settings = Settings(url, {"demo": Endpoint("http://receiver/events", "secret")}, "token")
    engine, sessions = open_database(url)
    Base.metadata.create_all(engine)
    client = TestClient(create_app(settings, sessions), headers={"Authorization": "Bearer token"})
    yield client, sessions, settings
    Base.metadata.drop_all(engine)
    engine.dispose()


def enqueue(client, key="key", payload=None):
    return client.post("/events", headers={"Idempotency-Key": key},
                       json={"endpoint": "demo", "payload": payload or {"order": 42}})


def test_api_idempotency(service):
    client, _, _ = service
    first = enqueue(client)
    assert first.status_code == 202
    duplicate = enqueue(client)
    assert duplicate.status_code == 200 and duplicate.json()["id"] == first.json()["id"]
    assert enqueue(client, payload={"order": 43}).status_code == 409
    assert client.post("/events", headers={"Idempotency-Key": "x"},
                       json={"endpoint": "unknown", "payload": {}}).status_code == 422
    assert client.get("/events/missing").status_code == 404
    assert client.get("/events/missing", headers={"Authorization": ""}).status_code == 401


def test_signed_retry_then_success(service):
    api, sessions, settings = service
    event_id = enqueue(api).json()["id"]
    with sessions.begin() as s:
        s.get(Delivery, event_id).due_at = 0

    now = [100]
    responses = iter([503, 204])

    def receiver(req):
        assert req.headers["x-relay-event"] == event_id
        assert req.headers["x-relay-signature"] == signature("secret", now[0], req.content)
        assert json.loads(req.content) == {"order": 42}
        return httpx.Response(next(responses))

    with httpx.Client(transport=httpx.MockTransport(receiver)) as client:
        assert process_one(sessions, settings, client, lambda: now[0])
        assert not process_one(sessions, settings, client, lambda: now[0])
        now[0] += 5
        assert process_one(sessions, settings, client, lambda: now[0])
    result = api.get(f"/events/{event_id}").json()
    assert result["status"] == "delivered"
    assert [a["outcome"] for a in result["attempts"]] == ["retry", "delivered"]


def test_lease_fencing(service):
    api, sessions, settings = service
    event_id = enqueue(api).json()["id"]
    with sessions.begin() as s:
        s.get(Delivery, event_id).due_at = 0
    original = claim(sessions, settings, 100)
    assert claim(sessions, settings, 101) is None
    recovered = claim(sessions, settings, 161)
    assert recovered.attempt == 2
    assert not finish(sessions, settings, original, 162, status_code=200)
    assert finish(sessions, settings, recovered, 162, status_code=404)
    result = api.get(f"/events/{event_id}").json()
    assert result["status"] == "failed"
    assert [a["outcome"] for a in result["attempts"]] == ["lease_expired", "failed"]


def test_attempt_limit(service):
    api, sessions, settings = service
    event_id = enqueue(api).json()["id"]
    with sessions.begin() as s:
        s.get(Delivery, event_id).due_at = 0
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(500))) as client:
        for i in range(settings.max_attempts):
            assert process_one(sessions, settings, client, lambda: 100 + i * 301)
    result = api.get(f"/events/{event_id}").json()
    assert result["status"] == "failed"
    assert len(result["attempts"]) == settings.max_attempts


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
def test_concurrent_claims(service):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    api, sessions, settings = service
    ids = {enqueue(api, key=f"event-{i}").json()["id"] for i in range(8)}
    with sessions.begin() as s:
        for event_id in ids:
            s.get(Delivery, event_id).due_at = 0

    barrier = Barrier(8)

    def reserve():
        barrier.wait()
        return claim(sessions, settings, 100)

    with ThreadPoolExecutor(max_workers=8) as pool:
        works = list(pool.map(lambda _: reserve(), range(8)))

    assert all(works)
    assert {work.id for work in works} == ids
