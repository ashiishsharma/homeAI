"""Answer generation. Runs in the worker, off the Alexa request path."""

import logging
import time

from . import search as web
from .config import Settings
from .deadline import Deadline
from .llm_client import LLMClient, Message
from .speech import UNAVAILABLE, to_speech

log = logging.getLogger(__name__)

# Leave at least this much of the job budget for generation itself.
_MIN_GENERATION_S = 5.0


def trim_history(history: list[Message], turns: int) -> list[Message]:
    """Keep the last ``turns`` exchanges (two messages each)."""
    limit = turns * 2
    return history[-limit:] if limit > 0 else []


class Agent:
    def __init__(self, settings: Settings, client: LLMClient) -> None:
        self._s = settings
        self._client = client

    def answer(self, utterance: str, history: list[Message]) -> str:
        started = time.monotonic()
        # A backstop, not a UX deadline: nobody is blocked on this. It only
        # stops a wedged generation from holding the single worker slot.
        deadline = Deadline(self._s.job_budget_s)

        messages: list[Message] = [{"role": "system", "content": self._s.system_prompt}]

        context = self._maybe_search(utterance, deadline)
        if context:
            messages.append({"role": "system", "content": context})

        messages.extend(history)
        messages.append({"role": "user", "content": utterance})

        result = self._client.stream_chat(messages, deadline)

        if result.failed:
            # No usable answer at all: a bad key, every free quota exhausted,
            # or the service unreachable. Not a truncation, so it is never
            # logged as one, and any partial text is not spoken.
            log.error(
                "LLM request failed after %.2fs: %s (fallback trail: %s)",
                time.monotonic() - started,
                result.reason,
                result.fallback_trail or "none",
            )
            return UNAVAILABLE

        speech = to_speech(result.text, result.truncated)

        # None of these should fire in normal use, so say so loudly rather
        # than quietly handing back a clipped reply -- and name the actual
        # cause, since each has a different remedy.
        if result.truncated and result.reason == "length":
            log.warning(
                "answer CUT SHORT at %d chars by the provider's output cap (%s). "
                "Consider asking for shorter answers in SYSTEM_PROMPT.",
                len(speech),
                result.routed_via or "unknown provider",
            )
        elif result.truncated and result.reason == "incomplete":
            log.warning(
                "answer CUT SHORT at %d chars: the stream ended early, without "
                "FreeLLMAPI's [DONE] marker (%s).",
                len(speech),
                result.routed_via or "unknown provider",
            )
        elif result.truncated:
            log.warning(
                "answer CUT SHORT at %d chars: generation hit the %.0fs backstop. "
                "Raise JOB_BUDGET_S if this recurs.",
                len(speech),
                self._s.job_budget_s,
            )

        log.info(
            "generated in %.2fs via %s (searched=%s truncated=%s chars=%d)",
            time.monotonic() - started,
            result.routed_via or "unknown provider",
            bool(context),
            result.truncated,
            len(speech),
        )
        return speech

    def _maybe_search(self, utterance: str, deadline: Deadline) -> str:
        if not self._s.search_enabled or not web.needs_fresh_info(utterance):
            return ""

        budget = min(self._s.search_budget_s, deadline.remaining() - _MIN_GENERATION_S)
        if budget <= 0:
            log.info("skipping search: not enough of the job budget left")
            return ""

        results = web.search(utterance, self._s.search_results, budget)
        return web.as_context(results)
