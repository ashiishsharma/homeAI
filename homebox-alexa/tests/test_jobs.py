"""The Redis boundary between the Alexa turn and the worker."""

import json
import time

import fakeredis

from homebox_alexa.config import Settings
from homebox_alexa.jobs import QUEUE_KEY, RESULT_PREFIX, UNSAVED_PREFIX, JobStore


def test_round_trip(store: JobStore):
    job_id = store.submit("I bought milk", "Anything else?", ["Pantry"], ["Rice"])

    job = store.take(timeout_s=1)

    assert job is not None
    assert (job.id, job.sentence, job.asked, job.places, job.items) == (
        job_id,
        "I bought milk",
        "Anything else?",
        ["Pantry"],
        ["Rice"],
    )

    store.publish(job_id, {"ok": True})
    assert store.collect(job_id, timeout_s=1) == {"ok": True}


def test_old_job_without_asked_or_items_is_read(store: JobStore):
    store._redis.lpush(
        QUEUE_KEY, json.dumps({"id": "1", "kind": "add", "sentence": "x", "places": []})
    )

    job = store.take(timeout_s=1)

    assert (job.id, job.sentence, job.asked, job.items) == ("1", "x", "", [])


def test_collect_returns_none_when_not_ready(store: JobStore):
    job_id = store.submit("milk", "", [], [])

    assert store.collect(job_id, timeout_s=0.1) is None


def test_collect_with_zero_timeout_does_not_block(store: JobStore):
    job_id = store.submit("milk", "", [], [])

    started = time.monotonic()
    assert store.collect(job_id, timeout_s=0) is None
    assert time.monotonic() - started < 0.05


def test_malformed_job_is_discarded(settings: Settings):
    fake = fakeredis.FakeRedis(decode_responses=True)
    store = JobStore(settings, client=fake)
    fake.lpush(QUEUE_KEY, "not json")

    assert store.take(timeout_s=1) is None


def test_result_expires(settings: Settings):
    fake = fakeredis.FakeRedis(decode_responses=True)
    store = JobStore(settings, client=fake)
    job_id = store.submit("the milk", "", [], [])

    store.publish(job_id, {"ok": False, "reason": "x"})

    assert 1 <= fake.ttl(f"{RESULT_PREFIX}{job_id}") <= 600


def test_socket_timeout_is_disabled():
    """redis-py 8 defaults to a 5s socket timeout, which kills every blocking
    read longer than that. It must be off, explicitly."""
    store = JobStore(Settings(_env_file=None))
    kwargs = store._redis.connection_pool.connection_kwargs

    assert kwargs["socket_timeout"] is None
    assert kwargs["socket_keepalive"] is True


# --- the note left when a session ends with something unsaved -------------------


def test_unsaved_note_is_taken_once_and_only_by_its_user(store: JobStore):
    store.remember_unsaved("user-1", {"said": "I bought butter"})

    assert store.take_unsaved("user-2") is None
    assert store.take_unsaved("user-1") == {"said": "I bought butter"}
    assert store.take_unsaved("user-1") is None


def test_unsaved_note_expires(store: JobStore, settings: Settings):
    store.remember_unsaved("user-1", {"said": "I bought butter"})
    ttl = store._redis.ttl(f"{UNSAVED_PREFIX}user-1")
    assert 0 < ttl <= settings.unsaved_ttl_s


def test_has_result(store: JobStore):
    assert not store.has_result("job-1")
    store.publish("job-1", {"ok": True})
    assert store.has_result("job-1")


def test_notes_never_raise_when_redis_is_down(settings: Settings):
    """A session ending can't speak, and a launch must still welcome you."""
    server = fakeredis.FakeServer()
    server.connected = False
    down = JobStore(settings, client=fakeredis.FakeRedis(server=server, decode_responses=True))

    down.remember_unsaved("user-1", {"said": "I bought butter"})
    assert down.take_unsaved("user-1") is None
    assert down.has_result("job-1") is False
