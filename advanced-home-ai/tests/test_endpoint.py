"""Checks on the public surface of the service."""

import importlib
import json
import threading

import fakeredis
import pytest
from fastapi.testclient import TestClient

from advanced_home_ai.config import get_settings
from advanced_home_ai.jobs import JobStore

TOKEN = "s3cret-endpoint-token"

ENVELOPE = json.dumps(
    {
        "version": "1.0",
        "session": {"new": True, "sessionId": "s", "application": {"applicationId": "a"}},
        "request": {"type": "LaunchRequest", "requestId": "r", "timestamp": "2026-08-29T00:00:00Z"},
    }
)


@pytest.fixture
def build_main(monkeypatch):
    """Rebuild the app module under given environment settings.

    ``main`` reads settings at import time, so the module is reloaded rather
    than patched. Redis is swapped for a fake afterwards.
    """

    def _build(fake_redis: bool = False, **env: str):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        module = importlib.reload(importlib.import_module("advanced_home_ai.main"))
        if fake_redis:
            module.store = JobStore(
                module.settings, client=fakeredis.FakeRedis(decode_responses=True)
            )
        return module

    yield _build

    # Leave the module as the rest of the suite expects to find it.
    get_settings.cache_clear()
    importlib.reload(importlib.import_module("advanced_home_ai.main"))


def fake_worker(store: JobStore, answer: str) -> threading.Thread:
    """Stands in for the worker container: take one job, publish one answer."""

    def run() -> None:
        job = store.take(timeout_s=3)
        if job is not None:
            store.publish(job.id, answer)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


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
    """Backwards compatible: the token is opt-in."""
    with TestClient(build_main(ENDPOINT_TOKEN="").app) as client:
        assert client.post("/alexa", content=ENVELOPE).status_code == 400


# --- plain /chat endpoint for LAN callers --------------------------------


def test_chat_returns_the_full_answer(build_main):
    """A LAN caller gets the whole reply in one response: no Amazon
    signature required, and no chunking."""
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    answer = " ".join(f"Sentence {i}." for i in range(500))

    worker = fake_worker(module.store, answer)
    with TestClient(module.app) as client:
        response = client.post(f"/chat/{TOKEN}", json={"utterance": "tell me everything"})
    worker.join(timeout=5)

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == answer
    assert isinstance(body["seconds"], float)


def test_chat_rejects_a_bad_token(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN)
    with TestClient(module.app) as client:
        response = client.post("/chat/wrong", json={"utterance": "hello"})

    assert response.status_code == 404


def test_chat_requires_a_non_empty_utterance(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN)
    with TestClient(module.app) as client:
        assert client.post(f"/chat/{TOKEN}", json={"utterance": ""}).status_code == 422
        assert client.post(f"/chat/{TOKEN}", json={}).status_code == 422


def test_chat_times_out_rather_than_hanging(build_main):
    """No worker running: the caller gets a 504 with the job id, not a
    connection held open forever."""
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="0.3")
    with TestClient(module.app) as client:
        response = client.post(f"/chat/{TOKEN}", json={"utterance": "slow one"})

    assert response.status_code == 504
    assert response.json()["job_id"]


def test_chat_session_carries_context_between_calls(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    store = module.store

    worker = fake_worker(store, "Frank Herbert.")
    with TestClient(module.app) as client:
        client.post(
            f"/chat/{TOKEN}", json={"utterance": "who wrote Dune", "session": "lan-1"}
        )
    worker.join(timeout=5)

    # The second call must carry the first exchange into the job.
    captured: list = []

    def capture() -> None:
        job = store.take(timeout_s=3)
        if job is not None:
            captured.append(job)
            store.publish(job.id, "1965.")

    thread = threading.Thread(target=capture, daemon=True)
    thread.start()
    with TestClient(module.app) as client:
        client.post(f"/chat/{TOKEN}", json={"utterance": "when", "session": "lan-1"})
    thread.join(timeout=5)

    assert captured, "the second call never reached the queue"
    assert captured[0].history == [
        {"role": "user", "content": "who wrote Dune"},
        {"role": "assistant", "content": "Frank Herbert."},
    ]


def test_chat_without_a_session_is_stateless(build_main):
    module = build_main(fake_redis=True, ENDPOINT_TOKEN=TOKEN, LAN_WAIT_S="5")
    store = module.store
    captured: list = []

    def capture() -> None:
        job = store.take(timeout_s=3)
        if job is not None:
            captured.append(job)
            store.publish(job.id, "answer")

    thread = threading.Thread(target=capture, daemon=True)
    thread.start()
    with TestClient(module.app) as client:
        client.post(f"/chat/{TOKEN}", json={"utterance": "standalone question"})
    thread.join(timeout=5)

    assert captured[0].history == []
