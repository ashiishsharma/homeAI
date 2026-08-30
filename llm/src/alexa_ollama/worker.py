"""Worker entrypoint: drains the job queue and generates answers.

Runs as its own container. Exactly one worker should run at a time — the GPU
has room for a single model and a single KV cache, so concurrency here would
only cause VRAM spill.
"""

import logging
import signal
import sys
from types import FrameType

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
        job = store.take(timeout_s=settings.queue_poll_s)
        if job is None:
            continue
        try:
            answer = agent.answer(job.utterance, job.history)
        except Exception:
            log.exception("job %s failed", job.id)
            answer = FALLBACK
        # Always publish: a turn waiting on this job must never hang.
        store.publish(job.id, answer)

    log.info("worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
