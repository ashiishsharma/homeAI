"""The worker's drain loop, and what it must survive.

The worker holds the only warmed copy of the model, so exiting is never a
cheap way to handle an error: the restart reloads several gigabytes from
cold, and under `restart: unless-stopped` a persistent fault turns into an
endless restart loop serving nothing.
"""

import types

import redis

from advanced_home_ai import worker as w


class _Recorder:
    """A JobStore stand-in that fails a given number of takes, then stops."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.takes = 0
        self.published: list[tuple[str, str]] = []

    def take(self, timeout_s: int):
        self.takes += 1
        if self.takes <= self.failures:
            raise redis.ConnectionError("redis is unreachable")
        # Implicit None: an empty poll, which is also how the loop is stopped.
        w._running = False

    def publish(self, job_id: str, answer: str) -> None:
        self.published.append((job_id, answer))


def _install(monkeypatch, store: _Recorder) -> None:
    monkeypatch.setattr(w, "JobStore", lambda settings: store)
    monkeypatch.setattr(
        w, "OllamaClient", lambda settings: types.SimpleNamespace(warm=lambda: True)
    )
    monkeypatch.setattr(w, "Agent", lambda settings, client: object())
    monkeypatch.setattr(w.time, "sleep", lambda _s: None)
    w._running = True


def test_queue_error_is_retried_rather_than_fatal(monkeypatch):
    """A Redis blip must not end the process. Before this was handled, an
    unreachable queue propagated out of take() and killed the worker on its
    very first poll, so the container never stayed up long enough to serve
    anything."""
    store = _Recorder(failures=1)
    _install(monkeypatch, store)

    assert w.main() == 0
    # Failed once, then came back and polled again under its own power.
    assert store.takes == 2


def test_repeated_queue_errors_keep_the_worker_alive(monkeypatch):
    store = _Recorder(failures=5)
    _install(monkeypatch, store)

    assert w.main() == 0
    assert store.takes == 6
