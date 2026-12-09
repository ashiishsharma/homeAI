"""Thin Ollama HTTP client with deadline-aware streaming."""

import json
import logging
from collections.abc import Iterable
from typing import Any

import httpx

from .config import Settings
from .deadline import Deadline

log = logging.getLogger(__name__)

Message = dict[str, str]


class OllamaClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self._s = settings
        self._client = client or httpx.Client(
            base_url=settings.ollama_url,
            timeout=httpx.Timeout(30.0, connect=settings.connect_timeout_s),
        )

    def _options(self, num_predict: int | None) -> dict[str, Any]:
        return {
            "num_ctx": self._s.num_ctx,
            "num_predict": num_predict if num_predict is not None else self._s.num_predict,
            "num_gpu": self._s.num_gpu,
        }

    def warm(self) -> bool:
        """Load the model into VRAM and pin it there.

        Called at startup so the first real Alexa turn doesn't pay the load
        cost, which on this hardware exceeds the whole response budget.

        Sends the same options as a real request, and must keep doing so:
        Ollama reloads the model when the options change, so warming it
        under a different offload or context setting would throw the load
        away on the first question and defeat the point of warming at all.
        """
        try:
            resp = self._client.post(
                "/api/chat",
                json={
                    "model": self._s.ollama_model,
                    "messages": [],
                    "stream": False,
                    "keep_alive": self._s.keep_alive,
                    "options": self._options(None),
                },
                timeout=httpx.Timeout(180.0, connect=self._s.connect_timeout_s),
            )
            resp.raise_for_status()
        except httpx.HTTPError:
            log.exception("failed to warm model %s", self._s.ollama_model)
            return False
        log.info("model %s warmed and pinned in VRAM", self._s.ollama_model)
        return True

    def stream_chat(
        self,
        messages: Iterable[Message],
        deadline: Deadline,
        num_predict: int | None = None,
    ) -> tuple[str, bool]:
        """Stream a reply, stopping early if the turn's budget runs out.

        Returns the text produced so far and whether it was cut short.
        Leaving the ``stream`` context closes the connection, which tells
        Ollama to abandon the rest of the generation.
        """
        payload = {
            "model": self._s.ollama_model,
            "messages": list(messages),
            "stream": True,
            "keep_alive": self._s.keep_alive,
            "options": self._options(num_predict),
        }

        parts: list[str] = []
        truncated = False
        budget = deadline.remaining()
        if budget <= 0:
            return "", True

        try:
            with self._client.stream(
                "POST",
                "/api/chat",
                json=payload,
                timeout=httpx.Timeout(budget, connect=self._s.connect_timeout_s),
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        log.warning("skipping malformed chunk from ollama: %r", line[:200])
                        continue
                    parts.append(chunk.get("message", {}).get("content", ""))
                    if chunk.get("done"):
                        break
                    if deadline.expired():
                        truncated = True
                        break
        except httpx.TimeoutException:
            truncated = True
        except httpx.HTTPError:
            log.exception("ollama chat request failed")
            return "".join(parts), True

        return "".join(parts), truncated
