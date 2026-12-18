"""The worker's drain loop, and what it must survive.

Exiting is never a useful way to handle an error: a restart fixes nothing a
wait wouldn't, and under `restart: unless-stopped` a persistent fault turns
into an endless restart loop serving nothing.
"""

import json
import logging
import types

import httpx
import redis
import respx

from homebox_alexa import worker as w
from homebox_alexa.config import Settings
from homebox_alexa.jobs import Job

JOB = Job(
    id="j1",
    sentence="two packets of milk and six eggs",
    asked="Anything else?",
    places=["Attic"],
    items=["Rice"],
)


class _Recorder:
    """A JobStore stand-in: fails some takes, hands out jobs, then stops."""

    def __init__(self, failures: int = 0, jobs: list[Job] | None = None, publish_fails=False):
        self.failures = failures
        self.jobs = list(jobs or [])
        self.publish_fails = publish_fails
        self.takes = 0
        self.published: list[tuple[str, dict]] = []

    def take(self, timeout_s: int):
        self.takes += 1
        if self.takes <= self.failures:
            raise redis.ConnectionError("redis is unreachable")
        if self.jobs:
            return self.jobs.pop(0)
        # An empty poll, which is also how the loop is stopped.
        w._running = False
        return None

    def publish(self, job_id: str, result: dict) -> None:
        if self.publish_fails:
            raise redis.ConnectionError("gone")
        self.published.append((job_id, result))


def _install(monkeypatch, store, settings=None, parse=None, real_client=False):
    settings = settings or Settings(
        _env_file=None, llm_api_key="k", llm_url="http://llm.test/v1", job_budget_s=120
    )
    monkeypatch.setattr(w, "get_settings", lambda: settings)
    monkeypatch.setattr(w, "JobStore", lambda s: store)
    if not real_client:
        monkeypatch.setattr(w, "LLMClient", lambda s: types.SimpleNamespace())
    if parse is not None:
        monkeypatch.setattr(w, "read_sentence", parse)
    monkeypatch.setattr(w.time, "sleep", lambda _s: None)
    w._running = True


def test_queue_error_is_retried_rather_than_fatal(monkeypatch):
    store = _Recorder(failures=1)
    _install(monkeypatch, store)

    assert w.main() == 0
    assert store.takes == 2


def test_repeated_queue_errors_keep_the_worker_alive(monkeypatch):
    store = _Recorder(failures=5)
    _install(monkeypatch, store)

    assert w.main() == 0
    assert store.takes == 6


def test_missing_api_key_is_reported_at_startup(monkeypatch, caplog):
    _install(
        monkeypatch,
        _Recorder(),
        settings=Settings(_env_file=None, llm_api_key="", llm_url="http://llm.test/v1"),
    )

    with caplog.at_level(logging.INFO):
        assert w.main() == 0

    assert "LLM_API_KEY is not set" in caplog.text


def test_missing_llm_url_is_reported_at_startup(monkeypatch, caplog):
    _install(
        monkeypatch, _Recorder(), settings=Settings(_env_file=None, llm_api_key="k", llm_url="")
    )

    with caplog.at_level(logging.INFO):
        assert w.main() == 0

    assert "LLM_URL is not set" in caplog.text


def test_job_is_parsed_and_published(monkeypatch):
    seen = []

    result = {
        "ok": True,
        "reading": {"answer": "", "places": [], "requests": []},
        "routed_via": "m",
        "reason": "",
        "model_seconds": 0.1,
    }

    def parse(client, sentence, asked, places, items, deadline):
        seen.append((sentence, asked, places, items))
        return result

    store = _Recorder(jobs=[JOB])
    _install(monkeypatch, store, parse=parse)

    assert w.main() == 0
    assert seen == [(JOB.sentence, "Anything else?", ["Attic"], ["Rice"])]
    assert store.published == [("j1", result)]


def test_parse_exception_publishes_a_failure(monkeypatch):
    def parse(*args):
        raise RuntimeError("boom")

    store = _Recorder(jobs=[JOB])
    _install(monkeypatch, store, parse=parse)

    assert w.main() == 0
    [(job_id, result)] = store.published
    assert job_id == "j1"
    assert result["ok"] is False


def test_publish_failure_keeps_the_worker_alive(monkeypatch):
    def parse(*args):
        return {"ok": True, "items": []}

    store = _Recorder(jobs=[JOB, JOB], publish_fails=True)
    _install(monkeypatch, store, parse=parse)

    assert w.main() == 0
    assert store.takes == 3


def test_deadline_is_the_job_budget(monkeypatch):
    budgets = []

    def parse(client, sentence, asked, places, items, deadline):
        budgets.append(deadline.remaining())
        return {"ok": True, "items": []}

    _install(
        monkeypatch,
        _Recorder(jobs=[JOB]),
        settings=Settings(_env_file=None, llm_api_key="k", llm_url="http://x/v1", job_budget_s=42),
        parse=parse,
    )

    w.main()

    assert 41 < budgets[0] <= 42


@respx.mock
def test_worker_never_touches_homebox(monkeypatch):
    """Only the model endpoint is mocked, and respx refuses every other
    request, so any call to Homebox (or anywhere else) would turn this
    job's result into a failure."""
    items = [
        {"name": n, "quantity": q, "unit": "", "place": "Refrigerator",
         "category": "Groceries", "all": False}
        for n, q in (("milk", 2), ("eggs", 6))
    ]  # fmt: skip
    reply = {
        "answer": "",
        "places": [],
        "requests": [{"intent": "add", "items": items, "target": ""}],
    }
    route = respx.post("http://llm.test/v1/chat/completions").mock(
        return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(reply)}}]}
        )
    )
    store = _Recorder(jobs=[JOB])
    _install(monkeypatch, store, real_client=True)

    assert w.main() == 0

    assert route.call_count == 1
    [(_, result)] = store.published
    assert result["ok"] is True
    assert len(result["reading"]["requests"][0]["items"]) == 2
