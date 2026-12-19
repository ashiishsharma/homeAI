"""Redis-backed state decoupling Alexa's turn from the model.

The Alexa request path only ever enqueues a parse job and waits a bounded
moment for its result. The worker calls the model with no Alexa deadline.
If a result isn't ready in time the turn says "say continue", and a later
turn collects it -- so a slow model costs an extra exchange rather than a
failed invocation.

Unlike advanced-home-ai, nothing here discards a pending job: the job is
something you bought or used up, and dropping it would lose that item
without telling you.
"""

import json
import logging
import uuid
from dataclasses import asdict, dataclass, field

import redis

from .config import Settings

log = logging.getLogger(__name__)

QUEUE_KEY = "homebox_alexa:jobs"
RESULT_PREFIX = "homebox_alexa:result:"
UNSAVED_PREFIX = "homebox_alexa:unsaved:"


@dataclass
class Job:
    id: str
    # Everything the user said, read whole by the model.
    sentence: str
    # What the assistant last asked, so "the fridge" reads as an answer and
    # "a kilo of rice" after "What else did you buy?" as an add.
    asked: str = ""
    # The household's place and item names, so the prompt can map "fridge"
    # to "Refrigerator" and "dahi" to "Curd" without the worker ever
    # touching Homebox.
    places: list[str] = field(default_factory=list)
    items: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> "Job":
        # A job queued by the previous release still has "kind" and no
        # "asked" or "items"; it is read all the same.
        data = json.loads(raw)
        return cls(
            id=data["id"],
            sentence=data["sentence"],
            asked=data.get("asked") or "",
            places=list(data.get("places") or []),
            items=list(data.get("items") or []),
        )


class JobStore:
    def __init__(self, settings: Settings, client: redis.Redis | None = None) -> None:
        self._s = settings
        # redis-py connects lazily, so constructing this touches no network.
        self._redis = client or redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            # Every read here is a blocking one -- BRPOP and BLPOP hold the
            # socket open for as long as the command's own timeout, which
            # runs to lan_wait_s on the /parse path. A client-side socket
            # timeout must therefore not apply at all.
            #
            # This is not the redis-py default. Version 8 sets
            # DEFAULT_SOCKET_TIMEOUT to 5s, and from_url leaves the key out
            # of connection_kwargs entirely, so Connection.__init__ supplies
            # it. With queue_poll_s also 5s the worker's BRPOP loses that
            # race on every single poll, and a perfectly healthy Redis looks
            # permanently unreachable. Passing it explicitly is also
            # version-proof.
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

    # --- producer side (the api) -----------------------------------------

    def submit(self, sentence: str, asked: str, places: list[str], items: list[str]) -> str:
        job = Job(
            id=uuid.uuid4().hex,
            sentence=sentence,
            asked=asked,
            places=list(places),
            items=list(items),
        )
        self._redis.lpush(QUEUE_KEY, job.to_json())
        log.info("queued job %s", job.id)
        return job.id

    def collect(self, job_id: str, timeout_s: float) -> dict | None:
        """Block for up to ``timeout_s`` for this job's result.

        Returns None if it isn't ready; the result stays for a later turn.
        """
        if timeout_s <= 0:
            return None
        try:
            popped = self._redis.blpop([f"{RESULT_PREFIX}{job_id}"], timeout=timeout_s)
        except redis.RedisError:
            log.exception("failed to read result for job %s", job_id)
            return None
        if not popped:
            return None
        try:
            return json.loads(popped[1])
        except json.JSONDecodeError:
            log.error("discarding malformed result for job %s", job_id)
            return {"ok": False, "reason": "malformed result"}

    def has_result(self, job_id: str) -> bool:
        """Whether this job's result is waiting to be collected."""
        try:
            return bool(self._redis.exists(f"{RESULT_PREFIX}{job_id}"))
        except redis.RedisError:
            log.exception("failed to check for the result of job %s", job_id)
            return False

    # --- what a session left unsaved (the api) ----------------------------
    #
    # When a session ends without the skill ending it (nobody answered),
    # whatever was still unsaved is noted here, per Alexa user, so the next
    # launch can say so. Neither side may fail a turn: a session ending
    # can't speak, and a launch must still welcome you.

    def remember_unsaved(self, user_id: str, note: dict) -> None:
        try:
            self._redis.set(
                f"{UNSAVED_PREFIX}{user_id}", json.dumps(note), ex=self._s.unsaved_ttl_s
            )
        except redis.RedisError:
            log.exception("failed to keep a note of an unsaved sentence")

    def take_unsaved(self, user_id: str) -> dict | None:
        key = f"{UNSAVED_PREFIX}{user_id}"
        try:
            pipe = self._redis.pipeline()
            pipe.get(key)
            pipe.delete(key)
            raw, _ = pipe.execute()
        except redis.RedisError:
            log.exception("failed to read the note of an unsaved sentence")
            return None
        if not raw:
            return None
        try:
            note = json.loads(raw)
        except json.JSONDecodeError:
            log.error("discarding a malformed note of an unsaved sentence")
            return None
        return note if isinstance(note, dict) else None

    # --- consumer side (the worker) --------------------------------------

    def take(self, timeout_s: int) -> Job | None:
        popped = self._redis.brpop([QUEUE_KEY], timeout=timeout_s)
        if not popped:
            return None
        try:
            return Job.from_json(popped[1])
        except (json.JSONDecodeError, KeyError, TypeError):
            log.exception("discarding malformed job payload")
            return None

    def publish(self, job_id: str, result: dict) -> None:
        key = f"{RESULT_PREFIX}{job_id}"
        pipe = self._redis.pipeline()
        pipe.lpush(key, json.dumps(result))
        # Expire so a result nobody came back for doesn't linger.
        pipe.expire(key, self._s.result_ttl_s)
        pipe.execute()
        log.info("published result for job %s", job_id)
