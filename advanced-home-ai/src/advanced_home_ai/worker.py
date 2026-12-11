"""Worker entrypoint: drains the job queue and generates answers.

Runs as its own container, and as exactly one. Answers come from FreeLLMAPI,
so nothing local limits concurrency any more; one worker is kept because it
is the simplest thing that serves one household, and because every request
spends free-tier rate limits that a second worker would only burn faster.
"""

import logging
import signal
import sys
import time
from types import FrameType

import redis

from .agent import Agent
from .config import get_settings
from .jobs import JobStore
from .llm_client import LLMClient
from .speech import FALLBACK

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
    agent = Agent(settings, client)

    if not settings.llm_api_key:
        # Every request will be rejected with 401. Not a reason to exit --
        # a restart can't fix configuration -- but it has to be unmissable.
        log.error(
            "LLM_API_KEY is not set: every question will fail. Copy the unified "
            "key from the FreeLLMAPI dashboard's Keys page into .env."
        )
    log.info("worker ready, answering via %s (model %s)", settings.llm_url, settings.llm_model)

    while _running:
        try:
            job = store.take(timeout_s=settings.queue_poll_s)
        except redis.RedisError:
            # Never die on a queue error: under `restart: unless-stopped` a
            # Redis problem would become an endless restart loop serving
            # nothing, and a restart fixes nothing a wait wouldn't. Wait and
            # try again instead.
            log.exception("queue unreachable, retrying in %ss", settings.queue_poll_s)
            time.sleep(settings.queue_poll_s)
            continue

        if job is None:
            continue

        try:
            answer = agent.answer(job.utterance, job.history)
        except Exception:
            log.exception("job %s failed", job.id)
            answer = FALLBACK

        try:
            # Always publish: a turn waiting on this job must never hang.
            store.publish(job.id, answer)
        except redis.RedisError:
            # The turn waiting on this answer will fall back to "still
            # working"; losing one answer beats losing the worker.
            log.exception("could not publish answer for job %s", job.id)

    log.info("worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
