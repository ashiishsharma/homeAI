"""End-to-end turn tests: real ask-sdk dispatch over a fake Redis."""

import json
import re
import threading

import pytest
from ask_sdk_core.serialize import DefaultSerializer
from ask_sdk_model import RequestEnvelope

from advanced_home_ai.jobs import QUEUE_KEY, JobStore
from advanced_home_ai.skill import (
    FORGOTTEN,
    GOODBYE,
    MORE_TO_COME,
    NOTHING_PENDING,
    STILL_THINKING,
    WELCOME,
    build_skill,
)

SERIALIZER = DefaultSerializer()
SESSION_ID = "sess-1"


def _envelope(
    request: dict,
    attributes: dict | None = None,
    session_id: str = SESSION_ID,
    user_id: str = "user-1",
) -> dict:
    return {
        "version": "1.0",
        "session": {
            "new": False,
            "sessionId": session_id,
            "application": {"applicationId": "app"},
            "attributes": attributes or {},
            "user": {"userId": user_id},
        },
        "context": {
            "System": {
                "application": {"applicationId": "app"},
                "user": {"userId": user_id},
            }
        },
        "request": request,
    }


def launch(session_id: str = SESSION_ID, user_id: str = "user-1") -> dict:
    return _envelope(
        {"type": "LaunchRequest", "requestId": "r0", "locale": "en-GB"},
        session_id=session_id,
        user_id=user_id,
    )


def start_over(attributes: dict | None = None) -> dict:
    return _envelope(
        {
            "type": "IntentRequest",
            "requestId": "r3",
            "locale": "en-GB",
            "intent": {"name": "AMAZON.StartOverIntent", "slots": {}},
        },
        attributes,
    )


def chat(
    query: str,
    attributes: dict | None = None,
    session_id: str = SESSION_ID,
    user_id: str = "user-1",
) -> dict:
    return _envelope(
        {
            "type": "IntentRequest",
            "requestId": "r1",
            "locale": "en-GB",
            "intent": {
                "name": "ChatIntent",
                "slots": {
                    "query": {
                        "name": "query",
                        "value": query,
                        "confirmationStatus": "NONE",
                        # Present on real requests; the handler reads it first.
                        "slotValue": {"type": "Simple", "value": query},
                    }
                },
            },
        },
        attributes,
        session_id=session_id,
        user_id=user_id,
    )


def cont(attributes: dict | None = None) -> dict:
    return intent("ContinueIntent", attributes)


def intent(name: str, attributes: dict | None = None) -> dict:
    return _envelope(
        {
            "type": "IntentRequest",
            "requestId": "r2",
            "locale": "en-GB",
            "intent": {"name": name, "slots": {}},
        },
        attributes,
    )


class Turn:
    """A dispatched turn, unwrapped into the bits the tests care about."""

    def __init__(self, response_envelope) -> None:
        self.attributes = response_envelope.session_attributes or {}
        response = response_envelope.response
        ssml = response.output_speech.ssml
        self.speech = re.sub(r"</?speak>", "", ssml).strip()
        self.ends_session = bool(response.should_end_session)
        self.directives = response.directives or []


def listens_for_a_question(turn: Turn) -> bool:
    """True when the turn elicits ChatIntent's query slot.

    Alexa then takes the user's next sentence whole as the slot's value, so a
    follow-up needs none of ChatIntent's carrier phrases ("what is", "tell
    me", ...) to be heard as a question.
    """
    return any(
        getattr(d, "object_type", None) == "Dialog.ElicitSlot"
        and d.slot_to_elicit == "query"
        and d.updated_intent is not None
        and d.updated_intent.name == "ChatIntent"
        for d in turn.directives
    )


def queued_jobs(store: JobStore) -> int:
    return store._redis.llen(QUEUE_KEY)


@pytest.fixture
def skill(settings, store):
    return build_skill(settings, store)


def invoke(skill, envelope_dict: dict) -> Turn:
    envelope = SERIALIZER.deserialize(json.dumps(envelope_dict), RequestEnvelope)
    return Turn(skill.invoke(envelope, None))


def fake_worker(store: JobStore, answer: str) -> threading.Thread:
    """Stands in for the worker container: take one job, publish one answer."""

    def run() -> None:
        job = store.take(timeout_s=2)
        if job is not None:
            store.publish(job.id, answer)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_launch_greets_and_opens_the_session(skill):
    assert invoke(skill, launch()).speech == WELCOME


def test_launch_says_which_skill_answered(skill):
    """Two skills share the Echo Dot -- "home ai" on the old local model and
    this one. The greeting is the only way to tell by ear which one opened."""
    assert "Advanced Home AI" in invoke(skill, launch()).speech


def test_history_outlives_the_session(skill, store):
    """Alexa mints a fresh session id on every invocation, so history keyed
    by it could never survive one conversation -- "open home ai" always
    started from nothing. Keyed by user, reopening resumes instead."""
    worker = fake_worker(store, "Boil it for seven minutes.")
    invoke(skill, chat("how long should I boil an egg", session_id="sess-1"))
    worker.join(timeout=2)

    # A brand new session, exactly what saying "open home ai" again produces.
    invoke(skill, launch(session_id="sess-2"))
    invoke(skill, chat("and for a soft yolk", session_id="sess-2"))

    queued = store.take(timeout_s=1)
    assert queued is not None
    assert [m["content"] for m in queued.history] == [
        "how long should I boil an egg",
        "Boil it for seven minutes.",
    ]


def test_history_is_not_shared_between_users(skill, store):
    """The key is per user, so one Echo household member's conversation must
    not leak into another's."""
    worker = fake_worker(store, "Boil it for seven minutes.")
    invoke(skill, chat("how long should I boil an egg", user_id="user-1"))
    worker.join(timeout=2)

    invoke(skill, chat("and for a soft yolk", user_id="user-2"))

    queued = store.take(timeout_s=1)
    assert queued is not None
    assert queued.history == []


def test_start_over_forgets_the_conversation(skill, store):
    """History outliving the session needs an escape hatch, or one bad
    exchange follows the user until history_ttl_s expires."""
    worker = fake_worker(store, "Boil it for seven minutes.")
    invoke(skill, chat("how long should I boil an egg"))
    worker.join(timeout=2)

    assert invoke(skill, start_over()).speech == FORGOTTEN

    invoke(skill, chat("and for a soft yolk"))
    queued = store.take(timeout_s=1)
    assert queued is not None
    assert queued.history == []


def test_answer_ready_in_time_is_spoken_on_the_same_turn(skill, store):
    worker = fake_worker(store, "Paris is the capital of France.")
    turn = invoke(skill, chat("what is the capital of France"))
    worker.join(timeout=2)

    assert turn.speech == "Paris is the capital of France."
    assert turn.attributes["pending_job"] is None


def test_slow_answer_defers_instead_of_failing(skill, store):
    """No worker is running, so the turn must not block or error."""
    turn = invoke(skill, chat("something slow"))

    assert turn.speech == STILL_THINKING
    assert turn.attributes["pending_job"]


def test_deferred_answer_is_delivered_on_continue(skill, store):
    first = invoke(skill, chat("something slow"))
    assert first.speech == STILL_THINKING

    # The worker finishes after the turn gave up.
    job = store.take(timeout_s=1)
    store.publish(job.id, "It finished eventually.")

    second = invoke(skill, cont(first.attributes))
    assert second.speech == "It finished eventually."


def test_long_answer_is_delivered_in_full_across_turns(skill, store):
    """Nothing is dropped: the pieces reassemble into the complete answer."""
    sentences = [f"This is sentence number {i}." for i in range(60)]
    answer = " ".join(sentences)
    assert len(answer) > 100  # exceeds the test chunk limit, so it must split

    worker = fake_worker(store, answer)
    turn = invoke(skill, chat("tell me everything"))
    worker.join(timeout=2)

    spoken = []
    assert turn.speech.endswith(MORE_TO_COME)
    spoken.append(turn.speech[: -len(MORE_TO_COME)].strip())

    attributes = turn.attributes
    for _ in range(50):
        if not attributes.get("answer_job"):
            break
        turn = invoke(skill, cont(attributes))
        attributes = turn.attributes
        text = turn.speech
        if text.endswith(MORE_TO_COME):
            text = text[: -len(MORE_TO_COME)].strip()
        spoken.append(text)

    assert " ".join(spoken) == answer


def test_continue_without_anything_pending_is_handled(skill):
    assert invoke(skill, cont()).speech == NOTHING_PENDING


def test_new_question_supersedes_an_unfinished_one(skill, store):
    first = invoke(skill, chat("first question"))
    old_job = first.attributes["pending_job"]

    # The worker answers the abandoned first question late.
    job = store.take(timeout_s=1)
    store.publish(job.id, "answer to the first question")

    second = invoke(skill, chat("second question", first.attributes))

    # The stale answer must not be spoken against the new question.
    assert second.speech == STILL_THINKING
    assert second.attributes["pending_job"] != old_job


# --- natural follow-ups ----------------------------------------------------
#
# ChatIntent's carrier phrases are only needed for Alexa to *recognise* a
# question. Whenever the skill is waiting for a new one, it elicits the query
# slot instead, and the next sentence is taken whole, however it is worded.


def test_launch_listens_for_a_question_without_starter_words(skill):
    assert listens_for_a_question(invoke(skill, launch()))


def test_complete_answer_listens_for_a_natural_follow_up(skill, store):
    worker = fake_worker(store, "Boil it for seven minutes.")
    turn = invoke(skill, chat("how long should I boil an egg"))
    worker.join(timeout=2)

    assert turn.speech == "Boil it for seven minutes."
    assert listens_for_a_question(turn)
    assert not turn.ends_session


def test_deferred_answer_waits_for_continue_not_a_question(skill):
    """While an answer is still coming, "continue" has to reach
    ContinueIntent. Eliciting the query slot here would bias Alexa towards
    hearing it as a new question, which would supersede the pending one."""
    turn = invoke(skill, chat("something slow"))

    assert turn.speech == STILL_THINKING
    assert not listens_for_a_question(turn)


def test_partial_answer_waits_for_continue_until_the_last_piece(skill, store):
    answer = " ".join(f"This is sentence number {i}." for i in range(60))
    worker = fake_worker(store, answer)
    turn = invoke(skill, chat("tell me everything"))
    worker.join(timeout=2)

    for _ in range(50):
        if not turn.attributes.get("answer_job"):
            break
        assert turn.speech.endswith(MORE_TO_COME)
        assert not listens_for_a_question(turn)
        turn = invoke(skill, cont(turn.attributes))

    assert not turn.speech.endswith(MORE_TO_COME)
    assert listens_for_a_question(turn)


@pytest.mark.parametrize(
    "request_envelope",
    [
        pytest.param(cont(), id="nothing-pending"),
        pytest.param(start_over(), id="start-over"),
        pytest.param(intent("AMAZON.HelpIntent"), id="help"),
        pytest.param(intent("AMAZON.FallbackIntent"), id="fallback"),
        pytest.param(chat(""), id="empty-question"),
    ],
)
def test_every_turn_that_asks_for_a_question_listens_for_one(skill, request_envelope):
    assert listens_for_a_question(invoke(skill, request_envelope))


@pytest.mark.parametrize("said", ["stop", "Cancel.", "never mind", "goodbye", "exit"])
def test_stop_heard_as_a_question_still_ends_the_session(skill, store, said):
    """While the query slot is being elicited, Alexa biases towards hearing
    the reply as the slot's value, and Amazon's docs don't promise that
    "stop" still reaches StopIntent. If it arrives as the question instead,
    it must still end the session, not go to the model and keep the user
    talking to a skill they asked to leave."""
    turn = invoke(skill, chat(said))

    assert turn.speech == GOODBYE
    assert turn.ends_session
    assert queued_jobs(store) == 0


def test_start_over_heard_as_a_question_still_forgets(skill, store):
    """Same risk as stop: heard as a question, "start over" would go to the
    model, which would cheerfully agree while the history stayed put."""
    worker = fake_worker(store, "Boil it for seven minutes.")
    invoke(skill, chat("how long should I boil an egg"))
    worker.join(timeout=2)

    turn = invoke(skill, chat("Start over."))
    assert turn.speech == FORGOTTEN
    assert queued_jobs(store) == 0

    invoke(skill, chat("and for a soft yolk"))
    queued = store.take(timeout_s=1)
    assert queued is not None
    assert queued.history == []


def test_a_question_merely_containing_stop_still_goes_to_the_model(skill, store):
    turn = invoke(skill, chat("how do I stop a dripping tap"))

    assert turn.speech == STILL_THINKING
    assert queued_jobs(store) == 1


def test_full_length_answer_is_delivered_verbatim_at_production_settings():
    """The real guarantee, at the real chunk size: a very long answer reaches
    the user complete, and no single response exceeds Alexa's 8000-character
    speech limit."""
    import fakeredis

    from advanced_home_ai.config import Settings

    prod = Settings(
        skill_id="", verify_requests=False, first_wait_s=2.0, followup_wait_s=2.0
    )
    assert prod.speech_chunk_chars == 6000

    store = JobStore(prod, client=fakeredis.FakeRedis(decode_responses=True))
    prod_skill = build_skill(prod, store)

    # ~25k characters: four full responses' worth.
    answer = " ".join(f"This is sentence number {i} of a very long answer." for i in range(500))
    assert len(answer) > 20_000

    worker = fake_worker(store, answer)
    turn = invoke(prod_skill, chat("tell me everything you know"))
    worker.join(timeout=3)

    spoken: list[str] = []
    attributes = None
    for _ in range(50):
        assert len(turn.speech) <= 8000, "a single response exceeded Alexa's speech limit"
        text = turn.speech
        if text.endswith(MORE_TO_COME):
            text = text[: -len(MORE_TO_COME)].strip()
        spoken.append(text)
        attributes = turn.attributes
        if not attributes.get("answer_job"):
            break
        turn = invoke(prod_skill, cont(attributes))

    assert len(spoken) > 1, "this answer should have needed several turns"
    assert " ".join(spoken) == answer
