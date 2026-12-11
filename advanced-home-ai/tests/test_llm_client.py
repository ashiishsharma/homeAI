"""The OpenAI-compatible streaming client that talks to FreeLLMAPI.

Three outcomes must stay distinguishable, because the agent says different
things for each: a complete answer, an answer that was cut short (the job
backstop or the provider's own output cap), and a request that failed
outright (bad key, every free quota exhausted, service unreachable).
"""

import json
import time

import httpx
import pytest
import respx

from advanced_home_ai.config import Settings
from advanced_home_ai.deadline import Deadline
from advanced_home_ai.llm_client import LLMClient

URL = "http://freellmapi.test/v1/chat/completions"
QUESTION = [{"role": "user", "content": "What is the capital of France?"}]


@pytest.fixture
def client() -> LLMClient:
    return LLMClient(
        Settings(
            llm_url="http://freellmapi.test/v1",
            llm_api_key="test-key",
            llm_model="auto:smart",
            verify_requests=False,
        )
    )


def event(payload: dict | str) -> bytes:
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return f"data: {body}\n\n".encode()


def delta(content: str | None, finish: str | None = None, **extra: str) -> bytes:
    return event(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1765300000,
            "model": "llama-3.3-70b",
            "choices": [
                {"index": 0, "delta": {"content": content, **extra}, "finish_reason": finish}
            ],
        }
    )


# FreeLLMAPI ends every stream with a usage chunk whose `choices` is empty.
USAGE = event(
    {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1765300000,
        "model": "llama-3.3-70b",
        "choices": [],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
    }
)
DONE = event("[DONE]")


def stream(*parts: bytes, status: int = 200, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        content=b"".join(parts),
        headers={"content-type": "text/event-stream", **(headers or {})},
    )


@respx.mock
def test_streamed_deltas_are_joined_into_the_answer(client: LLMClient):
    respx.post(URL).mock(
        return_value=stream(delta("Paris"), delta(" is the capital."), delta(None, "stop"), USAGE, DONE)
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.text == "Paris is the capital."
    assert result.truncated is False
    assert result.failed is False


@respx.mock
def test_request_carries_the_key_the_model_and_streaming(client: LLMClient):
    route = respx.post(URL).mock(return_value=stream(delta("Paris.", "stop"), DONE))

    client.stream_chat(QUESTION, Deadline(5.0))

    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer test-key"
    payload = json.loads(request.content)
    assert payload["model"] == "auto:smart"
    assert payload["stream"] is True
    assert payload["messages"] == QUESTION


@respx.mock
def test_nothing_in_the_request_caps_the_answer_length(client: LLMClient):
    """Answers are never shortened by choice. A max_tokens creeping into the
    request would silently clip every long answer."""
    route = respx.post(URL).mock(return_value=stream(delta("Paris.", "stop"), DONE))

    client.stream_chat(QUESTION, Deadline(5.0))

    payload = json.loads(route.calls[0].request.content)
    assert "max_tokens" not in payload
    assert "max_completion_tokens" not in payload


@respx.mock
def test_comments_and_other_sse_fields_are_ignored(client: LLMClient):
    body = (
        b": keep-alive\n\n"
        + delta("Paris")
        + b"event: ping\n\n"
        + b"\n"
        + delta(".", "stop")
        + DONE
    )
    respx.post(URL).mock(return_value=stream(body))

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.text == "Paris."
    assert result.failed is False


@respx.mock
def test_malformed_data_line_is_skipped(client: LLMClient):
    respx.post(URL).mock(
        return_value=stream(delta("Paris"), b"data: {not json\n\n", delta(".", "stop"), DONE)
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.text == "Paris."
    assert result.failed is False


@respx.mock
def test_reasoning_is_never_part_of_the_answer(client: LLMClient):
    """Reasoning models stream their thinking separately. It must not be read
    aloud as if it were the answer."""
    respx.post(URL).mock(
        return_value=stream(
            delta(None, reasoning_content="The user asks about France, so"),
            delta("Paris.", "stop"),
            DONE,
        )
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.text == "Paris."


@respx.mock
def test_complete_answer_is_never_trimmed(client: LLMClient):
    respx.post(URL).mock(
        return_value=stream(
            delta("A complete thought. And a trailing fragment"), delta(None, "stop"), DONE
        )
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.text == "A complete thought. And a trailing fragment"
    assert result.truncated is False


@respx.mock
def test_provider_output_cap_counts_as_truncated(client: LLMClient):
    """Nothing in the request caps the length, but a cloud provider applies
    its own output cap. Hitting it must be visible, not a silently clipped
    answer."""
    respx.post(URL).mock(
        return_value=stream(delta("The first half of a long answer"), delta(None, "length"), DONE)
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.text == "The first half of a long answer"
    assert result.truncated is True
    assert result.failed is False
    assert result.reason == "length"


@respx.mock
def test_quota_exhaustion_is_a_failure_not_a_truncation(client: LLMClient):
    respx.post(URL).mock(
        return_value=httpx.Response(
            429,
            json={"error": {"message": "All providers are rate limited"}},
            headers={"x-fallback-trail": "groq/llama-3.3-70b:429,cerebras/qwen-3:429"},
        )
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.failed is True
    assert result.truncated is False
    assert "429" in result.reason
    assert result.fallback_trail == "groq/llama-3.3-70b:429,cerebras/qwen-3:429"


@respx.mock
def test_rejected_key_is_a_failure(client: LLMClient):
    respx.post(URL).mock(
        return_value=httpx.Response(401, json={"error": {"message": "Invalid API key"}})
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.failed is True
    assert "401" in result.reason


@respx.mock
def test_error_chunk_mid_stream_is_a_failure(client: LLMClient):
    respx.post(URL).mock(
        return_value=stream(event({"error": {"message": "upstream provider failed"}}), DONE)
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.failed is True
    assert result.truncated is False
    assert "upstream provider failed" in result.reason


@respx.mock
def test_unreachable_service_is_a_failure(client: LLMClient):
    respx.post(URL).mock(side_effect=httpx.ConnectError("connection refused"))

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.failed is True
    assert result.truncated is False


@respx.mock
def test_stops_when_budget_runs_out(client: LLMClient):
    def slow_body():
        for word in ("one ", "two ", "three ", "four "):
            time.sleep(0.1)
            yield delta(word)

    respx.post(URL).mock(
        return_value=httpx.Response(
            200, content=slow_body(), headers={"content-type": "text/event-stream"}
        )
    )

    # Enough budget for the first chunks only; the rest is abandoned.
    result = client.stream_chat(QUESTION, Deadline(0.25))

    assert result.truncated is True
    assert result.failed is False
    assert result.reason == "deadline"
    assert result.text.startswith("one ")
    assert "four" not in result.text


@respx.mock
def test_expired_budget_does_not_call_the_service(client: LLMClient):
    route = respx.post(URL).mock(return_value=stream(delta("x", "stop"), DONE))

    result = client.stream_chat(QUESTION, Deadline(0.0))

    assert (result.text, result.truncated, result.failed) == ("", True, False)
    assert not route.called


@respx.mock
def test_the_answering_provider_is_reported(client: LLMClient):
    respx.post(URL).mock(
        return_value=stream(
            delta("Paris.", "stop"), DONE, headers={"x-routed-via": "groq/llama-3.3-70b"}
        )
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.routed_via == "groq/llama-3.3-70b"


@respx.mock
def test_stream_cut_off_before_done_counts_as_truncated(client: LLMClient):
    """FreeLLMAPI always ends a stream with [DONE]. A stream that just stops
    was cut off mid-answer, and must not be spoken as a complete one."""
    respx.post(URL).mock(return_value=stream(delta("Paris is the capital. Half an ans")))

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.truncated is True
    assert result.failed is False
    assert result.reason == "incomplete"


@respx.mock
def test_null_error_field_is_not_a_failure(client: LLMClient):
    """FreeLLMAPI passes provider chunk fields through, and some providers send
    "error": null on every chunk. Only an actual error object is a failure."""
    chunk = {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "model": "llama-3.3-70b",
        "error": None,
        "choices": [{"index": 0, "delta": {"content": "Paris."}, "finish_reason": "stop"}],
    }
    respx.post(URL).mock(return_value=stream(event(chunk), DONE))

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.failed is False
    assert result.text == "Paris."


@respx.mock
def test_non_object_chunk_is_skipped(client: LLMClient):
    respx.post(URL).mock(
        return_value=stream(delta("Paris"), b"data: [1, 2]\n\n", delta(".", "stop"), DONE)
    )

    result = client.stream_chat(QUESTION, Deadline(5.0))

    assert result.text == "Paris."
    assert result.failed is False
