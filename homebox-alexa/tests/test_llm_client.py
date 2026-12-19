"""The non-streaming JSON client for FreeLLMAPI, and how it reports failure."""

import json

import httpx
import pytest
import respx

from homebox_alexa.deadline import Deadline
from homebox_alexa.llm_client import LLMClient

URL = "http://llm.test/v1/chat/completions"
FORMAT = {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "object"}}}
MESSAGES = [{"role": "user", "content": "Adding: two eggs"}]


def _ok(content: str, **headers: str) -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"content": content}}]}, headers=headers
    )


@respx.mock
def test_request_asks_for_json_at_temperature_zero(settings):
    route = respx.post(URL).mock(return_value=_ok('{"items": []}'))

    LLMClient(settings).complete(MESSAGES, FORMAT, Deadline(10))

    sent = route.calls.last.request
    body = json.loads(sent.content)
    assert body["model"] == settings.llm_model
    assert body["stream"] is False
    assert body["temperature"] == 0
    assert body["response_format"] == FORMAT
    assert body["messages"] == MESSAGES
    assert sent.headers["authorization"] == "Bearer k"


@respx.mock
def test_success_returns_content_and_engine(settings):
    respx.post(URL).mock(
        return_value=_ok('{"items":[]}', **{"X-Routed-Via": "ollama-m1/qwen2.5:7b"})
    )

    done = LLMClient(settings).complete(MESSAGES, FORMAT, Deadline(10))

    assert done.text == '{"items":[]}'
    assert done.routed_via == "ollama-m1/qwen2.5:7b"
    assert done.failed is False


@pytest.mark.parametrize("status", [401, 429])
@respx.mock
def test_http_error_is_a_failure_with_trail(settings, status):
    respx.post(URL).mock(
        return_value=httpx.Response(
            status, text="nope", headers={"X-Fallback-Trail": "a:429,b:429"}
        )
    )

    done = LLMClient(settings).complete(MESSAGES, FORMAT, Deadline(10))

    assert done.failed is True
    assert done.reason.startswith(f"HTTP {status}")
    assert done.fallback_trail == "a:429,b:429"


@respx.mock
def test_unreachable_is_a_failure(settings):
    respx.post(URL).mock(side_effect=httpx.ConnectError("refused"))

    done = LLMClient(settings).complete(MESSAGES, FORMAT, Deadline(10))

    assert done.failed is True
    assert done.reason.startswith("unreachable")


@respx.mock
def test_timeout_is_a_failure(settings):
    respx.post(URL).mock(side_effect=httpx.ReadTimeout("slow"))

    done = LLMClient(settings).complete(MESSAGES, FORMAT, Deadline(10))

    assert done.failed is True
    assert done.reason == "timeout"


@respx.mock
def test_expired_deadline_sends_nothing(settings):
    route = respx.post(URL).mock(return_value=_ok("{}"))

    done = LLMClient(settings).complete(MESSAGES, FORMAT, Deadline(0))

    assert not route.called
    assert done.failed is True
    assert done.reason == "timeout"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
    ],
)
@respx.mock
def test_reply_without_content_is_a_failure(settings, response):
    respx.post(URL).mock(return_value=response)

    done = LLMClient(settings).complete(MESSAGES, FORMAT, Deadline(10))

    assert done.failed is True
    assert done.reason == "malformed reply"
