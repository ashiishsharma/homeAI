"""Worker entrypoint: drains the parse queue and asks the model.

Runs as its own container, and as exactly one: the M1's single Ollama model
serves one request at a time anyway. It only reads sentences into readings
through FreeLLMAPI and publishes them. It never touches Homebox -- every
rule and every write lives on the api side.
"""

import logging
import signal
import sys
import time
from types import FrameType

import redis

from .config import get_settings
from .deadline import Deadline
from .jobs import JobStore
from .llm_client import LLMClient
from .parsing import read_sentence

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger(__name__)

_running = True


def _stop(signum: int, frame: FrameType | None) -> None:
    global _running
    log.info("received signal %s, finishing current job then exiting", signum)
    _running = False


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    settings = get_settings()
    store = JobStore(settings)
    client = LLMClient(settings)

    # Neither is a reason to exit -- a restart can't fix configuration --
    # but both have to be unmissable.
    if not settings.llm_url:
        log.error(
            "LLM_URL is not set: every sentence will fail. Set it to the M1 Pro's "
            "FreeLLMAPI, e.g. http://<m1-lan-address>:3001/v1, in .env."
        )
    if not settings.llm_api_key:
        log.error(
            "LLM_API_KEY is not set: every sentence will fail. Copy the unified key "
            "from the M1's FreeLLMAPI dashboard (Keys page) into .env."
        )
    log.info("worker ready, parsing via %s (model %s)", settings.llm_url, settings.llm_model)

    while _running:
        try:
            job = store.take(timeout_s=settings.queue_poll_s)
        except redis.RedisError:
            # Never die on a queue error: under `restart: unless-stopped` a
            # Redis problem would become an endless restart loop serving
            # nothing. Wait and try again instead.
            log.exception("queue unreachable, retrying in %ss", settings.queue_poll_s)
            time.sleep(settings.queue_poll_s)
            continue

        if job is None:
            continue

        try:
            result = read_sentence(
                client,
                job.sentence,
                job.asked,
                job.places,
                job.items,
                Deadline(settings.job_budget_s),
            )
        except Exception as exc:
            log.exception("job %s failed", job.id)
            result = {"ok": False, "reading": {}, "reason": f"error: {type(exc).__name__}"}

        if result.get("ok"):
            log.info(
                "job %s read by %s in %.1fs (%d requests)",
                job.id,
                result.get("routed_via") or "?",
                result.get("model_seconds") or 0.0,
                len((result.get("reading") or {}).get("requests") or []),
            )
        else:
            log.warning(
                "job %s failed: %s (fallback trail: %s)",
                job.id,
                result.get("reason"),
                result.get("fallback_trail") or "-",
            )

        try:
            # Always publish: a turn waiting on this job must never hang.
            store.publish(job.id, result)
        except redis.RedisError:
            # The turn waiting on it falls back to "say continue"; losing one
            # result beats losing the worker.
            log.exception("could not publish result for job %s", job.id)

    log.info("worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
