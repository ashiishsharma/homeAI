"""OpenAI-compatible streaming client for FreeLLMAPI.

FreeLLMAPI puts the free tiers of many cloud providers behind one
`/v1/chat/completions` endpoint and fails over between them. This client
streams one reply and reports which of three things happened, because the
agent says something different for each:

- **complete**: the model finished on its own;
- **truncated**: the answer was cut short -- by the job backstop
  (``reason="deadline"``), by the provider's own output cap
  (``reason="length"``), or by the stream ending without its ``[DONE]``
  marker (``reason="incomplete"``); whatever text arrived is kept;
- **failed**: there is no usable answer at all -- a rejected key, every
  free quota exhausted, an error from the router, or the service being
  unreachable. This is not a truncation and must not be logged as one.
"""

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass

import httpx

from .config import Settings
from .deadline import Deadline

log = logging.getLogger(__name__)

Message = dict[str, str]

# How much of an error body to keep for the log line.
_ERROR_BODY_CHARS = 300


@dataclass
class Completion:
    text: str
    truncated: bool = False
    failed: bool = False
    # Why it was truncated or failed: "deadline", "length", "incomplete",
    # "HTTP 429: ...".
    reason: str = ""
    # FreeLLMAPI's X-Routed-Via: the provider/model that actually answered.
    routed_via: str = ""
    # FreeLLMAPI's X-Fallback-Trail: the hops it tried and why each failed.
    fallback_trail: str = ""


class LLMClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self._s = settings
        self._client = client or httpx.Client(
            base_url=settings.llm_url,
            timeout=httpx.Timeout(30.0, connect=settings.connect_timeout_s),
        )

    def stream_chat(self, messages: Iterable[Message], deadline: Deadline) -> Completion:
        """Stream a reply and report how it ended.

        Nothing in the request limits the length of the answer: there is
        deliberately no ``max_tokens``. Leaving the ``stream`` context closes
        the connection, which abandons the rest of a runaway generation.
        """
        budget = deadline.remaining()
        if budget <= 0:
            return Completion("", truncated=True, reason="deadline")

        payload = {"model": self._s.llm_model, "messages": list(messages), "stream": True}
        headers = {"Authorization": f"Bearer {self._s.llm_api_key}"}
        parts: list[str] = []
        routed_via = trail = ""

        def outcome(**kwargs) -> Completion:
            return Completion(
                "".join(parts), routed_via=routed_via, fallback_trail=trail, **kwargs
            )

        try:
            with self._client.stream(
                "POST",
                "/chat/completions",
                json=payload,
                headers=headers,
                timeout=httpx.Timeout(budget, connect=self._s.connect_timeout_s),
            ) as resp:
                routed_via = resp.headers.get("x-routed-via", "")
                trail = resp.headers.get("x-fallback-trail", "")
                if resp.status_code >= 400:
                    body = resp.read().decode("utf-8", "replace")[:_ERROR_BODY_CHARS]
                    return outcome(failed=True, reason=f"HTTP {resp.status_code}: {body}")

                finish = None
                done = False
                for line in resp.iter_lines():
                    # SSE: only `data:` lines carry chunks. Blank separators,
                    # `:` keep-alive comments and other fields are skipped.
                    if not line.startswith("data:"):
                        continue
                    data = line[len("data:") :].strip()
                    if data == "[DONE]":
                        done = True
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        log.warning("skipping malformed chunk from the LLM: %r", data[:200])
                        continue
                    if not isinstance(chunk, dict):
                        log.warning("skipping non-object chunk from the LLM: %r", data[:200])
                        continue
                    # Provider fields are passed through, and some send
                    # "error": null on every chunk; only a real error counts.
                    if chunk.get("error"):
                        return outcome(failed=True, reason=f"error from the LLM: {_message(chunk)}")
                    # The final usage chunk has an empty `choices`.
                    for choice in chunk.get("choices") or []:
                        # Only `content` is the answer. A reasoning model's
                        # `reasoning_content` is never spoken.
                        parts.append((choice.get("delta") or {}).get("content") or "")
                        finish = choice.get("finish_reason") or finish
                    if deadline.expired():
                        return outcome(truncated=True, reason="deadline")
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Caught before TimeoutException, which ConnectTimeout subclasses:
            # never having connected is a failure, not a cut-short answer.
            return outcome(failed=True, reason=f"unreachable: {exc}")
        except httpx.TimeoutException:
            return outcome(truncated=True, reason="deadline")
        except httpx.HTTPError as exc:
            return outcome(failed=True, reason=f"{type(exc).__name__}: {exc}")

        if finish == "length":
            return outcome(truncated=True, reason="length")
        if not done:
            # FreeLLMAPI always writes [DONE]; a stream that just stops was
            # cut off, so its last words may be half a sentence.
            return outcome(truncated=True, reason="incomplete")
        return outcome()


def _message(chunk: dict) -> str:
    error = chunk.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error)
    return str(error)
