"""Worker entrypoint: drains the job queue and generates answers.

Runs as its own container. Exactly one worker should run at a time — the GPU
has room for a single model and a single KV cache, so concurrency here would
only cause VRAM spill.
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
from .ollama_client import OllamaClient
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
    client = OllamaClient(settings)
    agent = Agent(settings, client)

    # Pull the model into VRAM before the first question arrives.
    client.warm()
    log.info("worker ready, waiting for jobs")

    while _running:
        try:
            job = store.take(timeout_s=settings.queue_poll_s)
        except redis.RedisError:
            # Never die on a queue error. Exiting would restart the container
            # and reload the model from cold, which costs far more than the
            # outage itself -- and under `restart: unless-stopped` a Redis
            # problem becomes an endless restart loop that holds no warmed
            # model at all. Wait and try again instead.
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
            # working"; losing one answer beats losing the warmed model.
            log.exception("could not publish answer for job %s", job.id)

    log.info("worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
