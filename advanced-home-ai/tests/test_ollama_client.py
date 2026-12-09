import json
import time

import httpx
import pytest
import respx

from advanced_home_ai.config import Settings
from advanced_home_ai.deadline import Deadline
from advanced_home_ai.ollama_client import OllamaClient

CHAT_URL = "http://127.0.0.1:11434/api/chat"


@pytest.fixture
def client() -> OllamaClient:
    return OllamaClient(Settings(ollama_url="http://127.0.0.1:11434", verify_requests=False))


def chunk(content: str, done: bool = False) -> bytes:
    return json.dumps({"message": {"content": content}, "done": done}).encode() + b"\n"


@respx.mock
def test_streams_until_done(client: OllamaClient):
    body = chunk("Hello") + chunk(" there") + chunk("", done=True)
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, content=body))

    text, truncated = client.stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    assert text == "Hello there"
    assert truncated is False


@respx.mock
def test_stops_when_budget_runs_out(client: OllamaClient):
    def slow_body():
        for word in ("one ", "two ", "three ", "four "):
            time.sleep(0.1)
            yield chunk(word)

    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, content=slow_body()))

    # Enough budget for the first chunks only; the rest is abandoned.
    text, truncated = client.stream_chat([{"role": "user", "content": "hi"}], Deadline(0.25))

    assert truncated is True
    assert text.startswith("one ")
    assert "four" not in text


@respx.mock
def test_expired_budget_does_not_call_ollama(client: OllamaClient):
    route = respx.post(CHAT_URL).mock(return_value=httpx.Response(200, content=chunk("x", True)))

    text, truncated = client.stream_chat([{"role": "user", "content": "hi"}], Deadline(0.0))

    assert (text, truncated) == ("", True)
    assert not route.called


@respx.mock
def test_malformed_chunk_is_skipped(client: OllamaClient):
    body = chunk("good ") + b"not json\n" + chunk("end", done=True)
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, content=body))

    text, truncated = client.stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    assert text == "good end"
    assert truncated is False


@respx.mock
def test_ollama_error_is_reported_not_raised(client: OllamaClient):
    respx.post(CHAT_URL).mock(return_value=httpx.Response(500))

    text, truncated = client.stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    assert (text, truncated) == ("", True)


@respx.mock
def test_generation_is_uncapped_by_default():
    """Nothing in the request tells Ollama to stop early: -1 is 'generate
    until the model is finished'. A regression here would silently start
    clipping every answer."""
    route = respx.post(CHAT_URL).mock(
        return_value=httpx.Response(200, content=chunk("x", done=True))
    )
    OllamaClient(Settings()).stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    payload = json.loads(route.calls[0].request.content)
    assert payload["options"]["num_predict"] == -1
    assert payload["keep_alive"] == -1


@respx.mock
def test_keep_alive_is_a_number_not_a_string():
    """Ollama decodes keep_alive as a Go duration. A JSON number is read as
    seconds, and any negative value means "never evict". A string goes
    through time.ParseDuration instead, which rejects "-1" for having no
    unit -- the request then fails with 400 and the model never loads at
    all. Quoting this value silently disables the entire service."""
    route = respx.post(CHAT_URL).mock(
        return_value=httpx.Response(200, content=chunk("x", done=True))
    )
    OllamaClient(Settings()).stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    payload = json.loads(route.calls[0].request.content)
    assert payload["keep_alive"] == -1
    assert not isinstance(payload["keep_alive"], str)


@respx.mock
def test_every_layer_is_offloaded_to_the_gpu():
    """Ollama's own estimator under-commits on the ZBook's P2000, running
    part of the model on CPU while VRAM sits free. Asking for all the
    layers is what keeps generation on the GPU."""
    route = respx.post(CHAT_URL).mock(
        return_value=httpx.Response(200, content=chunk("x", done=True))
    )
    OllamaClient(Settings()).stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    payload = json.loads(route.calls[0].request.content)
    assert payload["options"]["num_gpu"] == 99


@respx.mock
def test_warm_sends_the_same_options_as_generation():
    """Ollama reloads the model when options change, so warming it under a
    different offload or context setting would throw the load away on the
    first real question."""
    route = respx.post(CHAT_URL).mock(return_value=httpx.Response(200, json={}))
    client = OllamaClient(Settings())
    client.warm()
    client.stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    warm_payload = json.loads(route.calls[0].request.content)
    chat_payload = json.loads(route.calls[1].request.content)
    assert warm_payload["options"] == chat_payload["options"]


@respx.mock
def test_complete_generation_is_never_trimmed(client: OllamaClient):
    """A stream that reaches done=True is returned whole, including a final
    fragment with no sentence terminator."""
    body = chunk("A complete thought. And a trailing fragment") + chunk("", done=True)
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, content=body))

    text, truncated = client.stream_chat([{"role": "user", "content": "hi"}], Deadline(5.0))

    assert text == "A complete thought. And a trailing fragment"
    assert truncated is False
