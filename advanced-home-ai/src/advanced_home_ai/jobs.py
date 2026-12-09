"""Redis-backed state decoupling Alexa's turn from GPU generation.

The Alexa request path only ever enqueues a job and waits a bounded moment
for an answer. The worker generates without any deadline. If an answer isn't
ready in time the turn defers, and a later turn collects it — so a slow
generation costs an extra exchange rather than a failed invocation.

Conversation history and completed answers live here too, not in Alexa
session attributes, so that a long answer can't push the response past
Alexa's size limit.
"""

import json
import logging
import uuid
from dataclasses import dataclass, field

import redis

from .config import Settings
from .ollama_client import Message

log = logging.getLogger(__name__)

QUEUE_KEY = "advanced_home_ai:jobs"
_RESULT_PREFIX = "advanced_home_ai:result:"
_ANSWER_PREFIX = "advanced_home_ai:answer:"
_HISTORY_PREFIX = "advanced_home_ai:history:"


@dataclass
class Job:
    id: str
    utterance: str
    history: list[Message] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps({"id": self.id, "utterance": self.utterance, "history": self.history})

    @classmethod
    def from_json(cls, raw: str) -> "Job":
        data = json.loads(raw)
        return cls(id=data["id"], utterance=data["utterance"], history=data.get("history") or [])


class JobStore:
    def __init__(self, settings: Settings, client: redis.Redis | None = None) -> None:
        self._s = settings
        # redis-py connects lazily, so constructing this touches no network.
        self._redis = client or redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            # Every read here is a blocking one -- BRPOP and BLPOP hold the
            # socket open for as long as the command's own timeout, which
            # runs to lan_wait_s (300s) on the /chat path. A client-side
            # socket timeout must therefore not apply at all.
            #
            # This is not the redis-py default. Version 8 sets
            # DEFAULT_SOCKET_TIMEOUT to 5s, and from_url leaves the key out
            # of connection_kwargs entirely, so Connection.__init__ supplies
            # it. With queue_poll_s also 5s the worker's BRPOP lost that
            # race on every single poll, and a perfectly healthy Redis
            # looked permanently unreachable. Passing it explicitly is also
            # version-proof: it was the default on redis-py 5, where this
            # code was written.
            socket_timeout=None,
            # A dead peer still has to be noticed, which is what the socket
            # timeout would otherwise have done: bound the connect, and let
            # TCP keepalive catch a connection that dies mid-block.
            socket_connect_timeout=5,
            socket_keepalive=True,
        )

    def ping(self) -> bool:
        try:
            return bool(self._redis.ping())
        except redis.RedisError:
            return False

    # --- producer side (the Alexa request path) --------------------------

    def submit(self, utterance: str, history: list[Message]) -> str:
        job = Job(id=uuid.uuid4().hex, utterance=utterance, history=history)
        self._redis.lpush(QUEUE_KEY, job.to_json())
        log.info("queued job %s", job.id)
        return job.id

    def collect(self, job_id: str, timeout_s: float) -> str | None:
        """Block for up to ``timeout_s`` for this job's answer.

        Returns None if it isn't ready; the answer stays queued for a later
        turn to pick up.
        """
        if timeout_s <= 0:
            return None
        try:
            popped = self._redis.blpop([f"{_RESULT_PREFIX}{job_id}"], timeout=timeout_s)
        except redis.RedisError:
            log.exception("failed to read result for job %s", job_id)
            return None
        return popped[1] if popped else None

    def discard(self, job_id: str) -> None:
        """Drop a superseded job's answer so it can't surface out of order."""
        try:
            self._redis.delete(f"{_RESULT_PREFIX}{job_id}", f"{_ANSWER_PREFIX}{job_id}")
        except redis.RedisError:
            log.exception("failed to discard job %s", job_id)

    # --- delivering a long answer over several turns ---------------------

    def stash_answer(self, job_id: str, answer: str) -> None:
        """Keep the full answer so later turns can speak the rest of it."""
        self._redis.set(f"{_ANSWER_PREFIX}{job_id}", answer, ex=self._s.result_ttl_s)

    def load_answer(self, job_id: str) -> str | None:
        try:
            return self._redis.get(f"{_ANSWER_PREFIX}{job_id}")
        except redis.RedisError:
            log.exception("failed to load answer for job %s", job_id)
            return None

    # --- conversation history --------------------------------------------

    def load_history(self, session_id: str) -> list[Message]:
        try:
            raw = self._redis.get(f"{_HISTORY_PREFIX}{session_id}")
        except redis.RedisError:
            log.exception("failed to load history for session %s", session_id)
            return []
        if not raw:
            return []
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            log.warning("discarding malformed history for session %s", session_id)
            return []

    def save_history(self, session_id: str, history: list[Message]) -> None:
        try:
            self._redis.set(
                f"{_HISTORY_PREFIX}{session_id}",
                json.dumps(history),
                ex=self._s.history_ttl_s,
            )
        except redis.RedisError:
            log.exception("failed to save history for session %s", session_id)

    def clear_history(self, session_id: str) -> None:
        try:
            self._redis.delete(f"{_HISTORY_PREFIX}{session_id}")
        except redis.RedisError:
            log.exception("failed to clear history for session %s", session_id)

    # --- consumer side (the worker) --------------------------------------

    def take(self, timeout_s: int) -> Job | None:
        popped = self._redis.brpop([QUEUE_KEY], timeout=timeout_s)
        if not popped:
            return None
        try:
            return Job.from_json(popped[1])
        except (json.JSONDecodeError, KeyError):
            log.exception("discarding malformed job payload")
            return None

    def publish(self, job_id: str, answer: str) -> None:
        key = f"{_RESULT_PREFIX}{job_id}"
        pipe = self._redis.pipeline()
        pipe.lpush(key, answer)
        # Expire so an answer nobody came back for doesn't linger forever.
        pipe.expire(key, self._s.result_ttl_s)
        pipe.execute()
        log.info("published answer for job %s (%d chars)", job_id, len(answer))
