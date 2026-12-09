from advanced_home_ai.config import Settings
from advanced_home_ai.jobs import JobStore


def test_blocking_reads_are_not_cut_short_by_a_socket_timeout():
    """Every read here is a blocking one, so no client-side socket timeout
    may apply. redis-py 8 defaults it to 5s and from_url lets that default
    through; with queue_poll_s also 5s the worker's BRPOP lost the race on
    every poll and a healthy Redis looked permanently unreachable."""
    store = JobStore(Settings())
    # Lazy: builds the connection object without opening a socket.
    connection = store._redis.connection_pool.make_connection()

    assert connection.socket_timeout is None
    assert connection.socket_connect_timeout == 5


def test_submit_then_take_round_trips_the_job(store: JobStore):
    history = [{"role": "user", "content": "earlier"}]
    job_id = store.submit("what is the time", history)

    job = store.take(timeout_s=1)

    assert job is not None
    assert job.id == job_id
    assert job.utterance == "what is the time"
    assert job.history == history


def test_queue_is_fifo(store: JobStore):
    first = store.submit("one", [])
    second = store.submit("two", [])

    assert store.take(timeout_s=1).id == first
    assert store.take(timeout_s=1).id == second


def test_collect_returns_none_when_the_answer_is_not_ready(store: JobStore):
    job_id = store.submit("slow question", [])
    assert store.collect(job_id, timeout_s=0.1) is None


def test_published_answer_survives_until_a_later_turn_collects_it(store: JobStore):
    """The whole point of the queue: a turn can give up and come back."""
    job_id = store.submit("slow question", [])
    assert store.collect(job_id, timeout_s=0.1) is None

    store.publish(job_id, "The answer, eventually.")

    assert store.collect(job_id, timeout_s=0.1) == "The answer, eventually."


def test_discard_drops_a_superseded_answer(store: JobStore):
    job_id = store.submit("old question", [])
    store.publish(job_id, "stale answer")

    store.discard(job_id)

    assert store.collect(job_id, timeout_s=0.1) is None


def test_stashed_answer_is_readable_for_later_chunks(store: JobStore):
    store.stash_answer("job-1", "a very long answer")
    assert store.load_answer("job-1") == "a very long answer"


def test_history_round_trips_per_session(store: JobStore):
    store.save_history("sess-1", [{"role": "user", "content": "hi"}])

    assert store.load_history("sess-1") == [{"role": "user", "content": "hi"}]
    assert store.load_history("sess-2") == []

    store.clear_history("sess-1")
    assert store.load_history("sess-1") == []
