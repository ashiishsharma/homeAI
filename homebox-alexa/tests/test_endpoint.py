"""Checks on the public surface of the service."""

import importlib
import json
import threading

import fakeredis
import pytest
from fastapi.testclient import TestClient

from fakes import household
from homebox_alexa.config import get_settings
from homebox_alexa.jobs import Job, JobStore
from homebox_alexa.matching import place_names_for_model

TOKEN = "s3cret-endpoint-token"

ENVELOPE = json.dumps(
    {
        "version": "1.0",
        "session": {"new": True, "sessionId": "s", "application": {"applicationId": "a"}},
        "request": {"type": "LaunchRequest", "requestId": "r", "timestamp": "2026-12-16T00:00:00Z"},
    }
)

_MILK = {
    "name": "milk",
    "quantity": 2,
    "unit": "packet",
    "place": "Refrigerator",
    "category": "Groceries",
    "all": False,
}
RESULT = {
    "ok": True,
    "reading": {
        "answer": "",
        "places": [],
        "requests": [
            {"intent": "use", "items": [{**_MILK, "quantity": None, "all": True}], "target": ""},
            {"intent": "add", "items": [_MILK], "target": ""},
        ],
    },
    "routed_via": "m",
    "reason": "",
    "model_seconds": 1.2,
}


@pytest.fixture
def build_main(monkeypatch):
    """Rebuild the app module under given environment settings.

    ``main`` reads settings at import time, so the module is reloaded rather
    than patched. Redis and Homebox are swapped for fakes afterwards.
    """

    def _build(fake_redis: bool = False, **env: str):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        module = importlib.reload(importlib.import_module("homebox_alexa.main"))
        if fake_redis:
            module.store = JobStore(
                module.settings, client=fakeredis.FakeRedis(decode_responses=True)
            )
            module.hb = household()
        return module

    yield _build

    # Leave the module as the rest of the suite expects to find it.
    get_settings.cache_clear()
    importlib.reload(importlib.import_module("homebox_alexa.main"))


def fake_worker(store: JobStore, result: dict) -> tuple[threading.Thread, list[Job]]:
    """Stands in for the worker container: take one job, publish ``result``."""
    seen: list[Job] = []

    def run() -> None:
        job = store.take(timeout_s=3)
        if job is not None:
            seen.append(job)
            store.publish(job.id, result)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, seen


# --- health --------------------------------------------------------------


def test_health_reports_redis_down(build_main):
    """No Redis in the test environment, so health must say so rather than
    claim the service is ready to take traffic."""
    with TestClient(build_main(ENDPOINT_TOKEN="").app) as client:
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "redis": False}


# --- Alexa endpoint ------------------------------------------------------


def test_unsigned_request_is_rejected(build_main):
    """The tunnel is public, so an envelope without Amazon's signature must
    be refused before anything reaches the queue."""
    with TestClient(build_main(ENDPOINT_TOKEN="").app) as client:
        response = client.post("/alexa", content=ENVELOPE)

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid request signature"


def test_correct_token_reaches_signature_verification(build_main):
    """The token is a gate in front of verification, not a replacement for
    it: a correctly-tokenised but unsigned request is still refused."""
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        response = client.post(f"/alexa/{TOKEN}", content=ENVELOPE)

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid request signature"


def test_wrong_token_is_rejected_as_not_found(build_main):
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        response = client.post("/alexa/not-the-token", content=ENVELOPE)

    assert response.status_code == 404
    # A 401 would confirm the path is right and only the credential is wrong.
    assert response.json() == {"detail": "not found"}


def test_untokenised_path_is_closed_when_a_token_is_configured(build_main):
    """The bare path must not remain as a way around the token."""
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        assert client.post("/alexa", content=ENVELOPE).status_code == 404


def test_token_prefix_is_not_accepted(build_main):
    """Guards against a prefix/startswith comparison creeping in."""
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        assert client.post(f"/alexa/{TOKEN[:-1]}", content=ENVELOPE).status_code == 404
        assert client.post(f"/alexa/{TOKEN}extra", content=ENVELOPE).status_code == 404


def test_bare_path_still_works_when_no_token_is_configured(build_main):
    """The token is opt-in."""
    with TestClient(build_main(ENDPOINT_TOKEN="").app) as client:
        assert client.post("/alexa", content=ENVELOPE).status_code == 400


# --- the /parse test door for LAN callers -----------------------------------


def test_parse_requires_the_token(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="0.2")
    body = {"utterance": "I bought milk"}
    with TestClient(module.app) as client:
        for path in ("/parse/wrong", f"/parse/{TOKEN[:-1]}", f"/parse/{TOKEN}extra", "/parse"):
            response = client.post(path, json=body)
            assert response.status_code == 404, path
            assert response.json() == {"detail": "not found"}
    assert module.store._redis.llen("homebox_alexa:jobs") == 0


def test_parse_checks_the_token_before_the_body(build_main):
    """A bad or empty body must not reveal the door: a wrong token is a 404 first.

    Otherwise a mis-scoped tunnel shows anyone on the internet a 422 that
    names the body's fields, confirming the route exists.
    """
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="0.2")
    bodies = [
        {"json": {}},
        {"json": {"utterance": ""}},
        {"json": {"utterance": "milk", "kind": "eat"}},
        {"content": b"not json", "headers": {"Content-Type": "application/json"}},
        {},
    ]
    with TestClient(module.app) as client:
        for path in ("/parse/wrong", "/parse"):
            for body in bodies:
                response = client.post(path, **body)
                assert response.status_code == 404, (path, body)
                assert response.json() == {"detail": "not found"}
    assert module.store._redis.llen("homebox_alexa:jobs") == 0


def test_parse_returns_the_reading_engine_and_timing(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    thread, seen = fake_worker(module.store, RESULT)
    said = "I finished the milk and bought two new packets"
    with TestClient(module.app) as client:
        response = client.post(
            f"/parse/{TOKEN}", json={"utterance": said, "asked": "Anything else?"}
        )
    thread.join(5)

    assert response.status_code == 200
    body = response.json()
    for key in ("ok", "reading", "routed_via", "reason", "model_seconds"):
        assert body[key] == RESULT[key]
    assert "items" not in body
    assert isinstance(body["seconds"], float)
    assert (seen[0].sentence, seen[0].asked) == (said, "Anything else?")


def test_parse_asks_nothing_unless_told(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    thread, seen = fake_worker(module.store, RESULT)
    with TestClient(module.app) as client:
        client.post(f"/parse/{TOKEN}", json={"utterance": "I bought milk"})
    thread.join(5)
    assert seen[0].asked == ""


def test_parse_never_writes_to_homebox(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    thread, _ = fake_worker(module.store, RESULT)
    with TestClient(module.app) as client:
        assert client.post(f"/parse/{TOKEN}", json={"utterance": "I bought milk"}).status_code == 200
    thread.join(5)
    assert module.hb.writes == []


def test_parse_sends_place_and_item_names(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    thread, seen = fake_worker(module.store, RESULT)
    with TestClient(module.app) as client:
        client.post(f"/parse/{TOKEN}", json={"utterance": "I bought milk"})
    thread.join(5)
    assert seen[0].places == place_names_for_model(module.hb.places())
    assert "Refrigerator" in seen[0].places
    assert "Guest room Almirah" in seen[0].places
    assert seen[0].items == sorted({i.name for i in module.hb.items()})
    assert "Rice" in seen[0].items


def test_parse_works_with_homebox_down(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    module.hb.fail = True
    thread, seen = fake_worker(module.store, RESULT)
    with TestClient(module.app) as client:
        response = client.post(f"/parse/{TOKEN}", json={"utterance": "I bought milk"})
    thread.join(5)
    assert response.status_code == 200
    assert seen[0].places == []
    assert seen[0].items == []


def test_parse_times_out_with_504(build_main):
    """No worker running: the caller gets a 504, not a connection held open."""
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="0.2")
    with TestClient(module.app) as client:
        response = client.post(f"/parse/{TOKEN}", json={"utterance": "I bought milk"})

    assert response.status_code == 504
    assert response.json() == {"detail": "timed out waiting for the model"}


def test_parse_validates_its_input(build_main):
    # A short wait, so input that wrongly gets through fails fast with a 504.
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="0.5")
    with TestClient(module.app) as client:
        assert client.post(f"/parse/{TOKEN}", json={"utterance": ""}).status_code == 422
        assert client.post(f"/parse/{TOKEN}", json={}).status_code == 422
        assert client.post(f"/parse/{TOKEN}", json={"utterance": "milk", "asked": 3}).status_code == 422


def test_parse_ignores_an_unknown_field(build_main):
    # A stage-1 caller still sending "kind" isn't turned away.
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    thread, seen = fake_worker(module.store, RESULT)
    with TestClient(module.app) as client:
        response = client.post(f"/parse/{TOKEN}", json={"utterance": "milk", "kind": "eat"})
    thread.join(5)
    assert response.status_code == 200
    assert seen[0].sentence == "milk"
