"""OpenAI-compatible JSON client for the M1 Pro's FreeLLMAPI.

One non-streaming request per sentence: Home Box AI integration needs a small JSON object,
not prose, so there is nothing to gain from streaming. The client reports
either the reply's text or a failure with its reason, plus the two
FreeLLMAPI headers that say which engine answered (``X-Routed-Via``) and
which hops it tried on the way (``X-Fallback-Trail``).

Unlike advanced-home-ai there is no "truncated" outcome: half a JSON object
is no answer at all, so a timeout is a failure.
"""

import logging
from dataclasses import dataclass

import httpx

from .config import Settings
from .deadline import Deadline

log = logging.getLogger(__name__)

# How much of an error body to keep for the log line.
_ERROR_BODY_CHARS = 300


@dataclass
class Completion:
    text: str = ""
    failed: bool = False
    # Why it failed: "timeout", "unreachable: ...", "HTTP 429: ...",
    # "malformed reply".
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

    def complete(
        self, messages: list[dict], response_format: dict, deadline: Deadline
    ) -> Completion:
        """Ask for one JSON reply, bounded by ``deadline``."""
        budget = deadline.remaining()
        if budget <= 0:
            return Completion(failed=True, reason="timeout")

        payload = {
            "model": self._s.llm_model,
            "messages": messages,
            "stream": False,
            # Extraction, not conversation: the same sentence should always
            # give the same items.
            "temperature": 0,
            "response_format": response_format,
        }
        headers = {"Authorization": f"Bearer {self._s.llm_api_key}"}

        try:
            resp = self._client.post(
                "/chat/completions",
                json=payload,
                headers=headers,
                timeout=httpx.Timeout(budget, connect=self._s.connect_timeout_s),
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Caught before TimeoutException, which ConnectTimeout subclasses:
            # never having connected means FreeLLMAPI is down, not slow.
            return Completion(failed=True, reason=f"unreachable: {exc}")
        except httpx.TimeoutException:
            return Completion(failed=True, reason="timeout")
        except httpx.HTTPError as exc:
            return Completion(failed=True, reason=f"{type(exc).__name__}: {exc}")

        routed_via = resp.headers.get("x-routed-via", "")
        trail = resp.headers.get("x-fallback-trail", "")

        if resp.status_code >= 400:
            body = resp.text[:_ERROR_BODY_CHARS]
            return Completion(
                failed=True,
                reason=f"HTTP {resp.status_code}: {body}",
                routed_via=routed_via,
                fallback_trail=trail,
            )

        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            content = None
        if not isinstance(content, str):
            return Completion(
                failed=True, reason="malformed reply", routed_via=routed_via, fallback_trail=trail
            )

        return Completion(text=content, routed_via=routed_via, fallback_trail=trail)
