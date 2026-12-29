"""The public surface: the two gates in front of the skill, and /health."""

import importlib
import json

import pytest
from fastapi.testclient import TestClient

from fakes import OPENHAB_TOKEN, OPENHAB_URL
from openhab_alexa.config import get_settings

TOKEN = "s3cret-endpoint-token"

ENVELOPE = json.dumps(
    {
        "version": "1.0",
        "session": {"new": True, "sessionId": "s", "application": {"applicationId": "a"}},
        "request": {"type": "LaunchRequest", "requestId": "r", "timestamp": "2026-12-28T00:00:00Z"},
    }
)


@pytest.fixture
def build_main(monkeypatch):
    """Rebuild the app module under the given environment.

    ``main`` reads settings at import time, so the module is reloaded rather
    than patched.
    """

    def _build(**env: str):
        monkeypatch.setenv("OPENHAB_URL", OPENHAB_URL)
        monkeypatch.setenv("OPENHAB_TOKEN", OPENHAB_TOKEN)
        monkeypatch.setenv("SKILL_ID", "")
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        return importlib.reload(importlib.import_module("openhab_alexa.main"))

    yield _build

    get_settings.cache_clear()


# --- Alexa endpoint ------------------------------------------------------


def test_unsigned_request_is_rejected(build_main, openhab_mock):
    """The tunnel is public: no Amazon signature, no switching."""
    with TestClient(build_main(ENDPOINT_TOKEN="").app) as client:
        response = client.post("/alexa", content=ENVELOPE)

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid request signature"
    assert openhab_mock.calls.call_count == 0


def test_correct_token_reaches_signature_verification(build_main, openhab_mock):
    """The token is a gate in front of verification, not a replacement for it."""
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        response = client.post(f"/alexa/{TOKEN}", content=ENVELOPE)

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid request signature"


def test_wrong_token_is_rejected_as_not_found(build_main, openhab_mock):
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        response = client.post("/alexa/not-the-token", content=ENVELOPE)

    assert response.status_code == 404
    # A 401 would confirm the path is right and only the credential is wrong.
    assert response.json() == {"detail": "not found"}


def test_untokenised_path_is_closed_when_a_token_is_configured(build_main, openhab_mock):
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        assert client.post("/alexa", content=ENVELOPE).status_code == 404


def test_token_prefix_and_suffix_are_not_accepted(build_main, openhab_mock):
    with TestClient(build_main(ENDPOINT_TOKEN=TOKEN).app) as client:
        assert client.post(f"/alexa/{TOKEN[:-1]}", content=ENVELOPE).status_code == 404
        assert client.post(f"/alexa/{TOKEN}extra", content=ENVELOPE).status_code == 404


def test_bare_path_works_when_no_token_is_configured(build_main, openhab_mock):
    with TestClient(build_main(ENDPOINT_TOKEN="").app) as client:
        assert client.post("/alexa", content=ENVELOPE).status_code == 400


def test_a_verified_request_reaches_the_skill(build_main, openhab_mock):
    """With verification off (offline testing only), the envelope is served."""
    module = build_main(ENDPOINT_TOKEN=TOKEN, VERIFY_REQUESTS="false")
    with TestClient(module.app) as client:
        response = client.post(f"/alexa/{TOKEN}", content=ENVELOPE)

    assert response.status_code == 200
    speech = response.json()["response"]["outputSpeech"]["ssml"]
    assert "Home Geyser and Drive Way Light" in speech


# --- health --------------------------------------------------------------


def test_health_with_openhab_up(build_main, openhab_mock):
    with TestClient(build_main().app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "openhab": True, "devices": 2}


def test_health_with_openhab_down(build_main, openhab_mock):
    openhab_mock["items"].respond(401)
    with TestClient(build_main().app) as client:
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "openhab": False, "devices": 0}
