"""Alexa intent handlers.

Alexa is used purely as speech-to-text and text-to-speech: a turn hands the
transcript to the queue and speaks back whatever is ready. No handler blocks
on generation for longer than its wait budget, and no answer is ever
shortened — one too long for a single response is spoken across turns.

Every turn that waits for a new question elicits ChatIntent's query slot, so
the user's next sentence is taken whole, however it is worded. ChatIntent's
carrier phrases ("what is", "tell me", ...) are then needed only to open with
a question in one breath ("ask advanced home ai what is ..."). Turns waiting
for "continue" do not elicit, or "continue" would be heard as a question.
"""

import logging
import re

from ask_sdk_core.dispatch_components import AbstractExceptionHandler, AbstractRequestHandler
from ask_sdk_core.handler_input import HandlerInput
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.utils import is_intent_name, is_request_type
from ask_sdk_model import Intent, IntentConfirmationStatus, Slot, SlotConfirmationStatus
from ask_sdk_model.dialog import ElicitSlotDirective

from . import progressive
from .agent import trim_history
from .config import Settings
from .jobs import JobStore
from .speech import split_for_speech

log = logging.getLogger(__name__)

WELCOME = "Advanced Home AI here. What would you like to ask?"
REPROMPT = "What else would you like to know?"
HELP = (
    "Ask me anything and I'll answer. I remember what we were talking about, "
    "so say start over to forget it. Say stop when you're done."
)
GOODBYE = "Goodbye."
UNCLEAR = "Sorry, I didn't catch that. What would you like to ask?"
ERROR = "Sorry, something went wrong on my end. Try again in a moment."
THINKING = "Let me think about that."
STILL_THINKING = "I'm still working on that. Say continue when you're ready."
NOTHING_PENDING = "I don't have anything pending. What would you like to ask?"
MORE_TO_COME = "Say continue to hear the rest."
FORGOTTEN = "Okay, I've forgotten what we were talking about. What would you like to ask?"

PENDING_JOB_KEY = "pending_job"
PENDING_UTTERANCE_KEY = "pending_utterance"
ANSWER_JOB_KEY = "answer_job"
CHUNK_INDEX_KEY = "chunk_index"

# Must match alexa/interaction-model.json, which declares the dialog model
# that makes eliciting this slot legal. test_interaction_model.py pins it.
CHAT_INTENT = "ChatIntent"
QUERY_SLOT = "query"

# While the query slot is being elicited, Alexa biases towards hearing any
# reply as the slot's value, and Amazon doesn't document that "stop" or
# "start over" still reach their own intents then. These exact replies are
# therefore honoured even when they arrive as a question.
_STOP_PHRASES = frozenset(
    {
        "stop",
        "cancel",
        "exit",
        "quit",
        "goodbye",
        "good bye",
        "bye",
        "never mind",
        "nevermind",
        "that's all",
        "that is all",
        "no thanks",
        "no thank you",
    }
)
_START_OVER_PHRASES = frozenset({"start over", "start again", "restart", "reset"})
_NOT_WORDS = re.compile(r"[^\w' ]+")


def _session_id(handler_input: HandlerInput) -> str:
    return handler_input.request_envelope.session.session_id


def _history_key(handler_input: HandlerInput) -> str:
    """Key conversation history by user, not by session.

    Alexa mints a fresh session id on every invocation, so history keyed by
    it could never outlive a single conversation: saying "open home ai"
    again always started from nothing, however recently you had been
    talking. The user id is stable across sessions for this skill, so a
    follow-up still finds its context after a session has closed and been
    reopened.

    ``history_ttl_s`` is what bounds this now rather than the session
    lifetime, so that is the knob for how long the assistant remembers.
    """
    envelope = handler_input.request_envelope
    for holder in (getattr(envelope.context, "system", None), envelope.session):
        user_id = getattr(getattr(holder, "user", None), "user_id", None)
        if user_id:
            return user_id
    # Degrade to per-session rather than risk pooling two users' history.
    return _session_id(handler_input)


def _slot_value(handler_input: HandlerInput, name: str) -> str | None:
    """Read a slot from either envelope shape.

    Current Alexa requests carry the transcript in ``slotValue``; older ones
    only set ``value``. Both are accepted so a change on Amazon's side can't
    silently turn every question into "I didn't catch that".
    """
    intent = getattr(handler_input.request_envelope.request, "intent", None)
    slots = getattr(intent, "slots", None) or {}
    slot = slots.get(name)
    if slot is None:
        return None

    slot_value = getattr(slot, "slot_value", None)
    return getattr(slot_value, "value", None) or getattr(slot, "value", None)


def _listen_for_question(handler_input: HandlerInput, speech: str):
    """Speak, then take the user's next sentence whole as a new question.

    Eliciting the query slot is what lifts the carrier-phrase requirement:
    Amazon allows a bare SearchQuery utterance only as the answer to a slot
    elicitation. The directive is legal from any request, LaunchRequest
    included, because ``updated_intent`` names the intent to switch to.
    """
    elicit = ElicitSlotDirective(
        slot_to_elicit=QUERY_SLOT,
        updated_intent=Intent(
            name=CHAT_INTENT,
            confirmation_status=IntentConfirmationStatus.NONE,
            slots={
                QUERY_SLOT: Slot(name=QUERY_SLOT, confirmation_status=SlotConfirmationStatus.NONE)
            },
        ),
    )
    return handler_input.response_builder.speak(speech).ask(REPROMPT).add_directive(elicit).response


def _normalise(utterance: str) -> str:
    return " ".join(_NOT_WORDS.sub(" ", utterance.lower()).split())


def _speak_chunk(handler_input: HandlerInput, chunks: list[str], index: int):
    """Speak one piece of an answer, offering the rest if there is more."""
    attributes = handler_input.attributes_manager.session_attributes
    speech = chunks[index]
    more = index + 1 < len(chunks)

    if more:
        attributes[CHUNK_INDEX_KEY] = index + 1
        return handler_input.response_builder.speak(f"{speech} {MORE_TO_COME}").ask(
            MORE_TO_COME
        ).response

    attributes[ANSWER_JOB_KEY] = None
    attributes[CHUNK_INDEX_KEY] = 0
    return _listen_for_question(handler_input, speech)


def _deliver(handler_input: HandlerInput, store: JobStore, settings: Settings, wait_s: float):
    """Wait briefly for the pending answer, or defer it to the next turn."""
    attributes = handler_input.attributes_manager.session_attributes
    job_id = attributes.get(PENDING_JOB_KEY)
    utterance = attributes.get(PENDING_UTTERANCE_KEY) or ""

    answer = store.collect(job_id, wait_s) if job_id else None

    if answer is None:
        # Not an error: the job is still running and the session stays open,
        # so the next turn picks it up wherever it got to.
        return handler_input.response_builder.speak(STILL_THINKING).ask(STILL_THINKING).response

    history_key = _history_key(handler_input)
    history = store.load_history(history_key) + [
        {"role": "user", "content": utterance},
        {"role": "assistant", "content": answer},
    ]
    store.save_history(history_key, trim_history(history, settings.history_turns))

    attributes[PENDING_JOB_KEY] = None
    attributes[PENDING_UTTERANCE_KEY] = None

    # Held in Redis rather than session attributes: a long answer would
    # otherwise push the Alexa response past its size limit.
    store.stash_answer(job_id, answer)
    attributes[ANSWER_JOB_KEY] = job_id

    chunks = split_for_speech(answer, settings.speech_chunk_chars)
    return _speak_chunk(handler_input, chunks, 0)


class LaunchHandler(AbstractRequestHandler):
    def __init__(self, store: JobStore) -> None:
        self._store = store

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_request_type("LaunchRequest")(handler_input)

    def handle(self, handler_input: HandlerInput):
        # Per-session scratch state is reset, but conversation history is
        # deliberately NOT: it is keyed by user and outlives the session, so
        # reopening the skill resumes rather than starts over. Say "start
        # over" to forget it, or let history_ttl_s expire.
        handler_input.attributes_manager.session_attributes.update(
            {
                PENDING_JOB_KEY: None,
                PENDING_UTTERANCE_KEY: None,
                ANSWER_JOB_KEY: None,
                CHUNK_INDEX_KEY: 0,
            }
        )
        return _listen_for_question(handler_input, WELCOME)


class ChatHandler(AbstractRequestHandler):
    def __init__(self, store: JobStore, settings: Settings) -> None:
        self._store = store
        self._s = settings

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name(CHAT_INTENT)(handler_input)

    def handle(self, handler_input: HandlerInput):
        utterance = _slot_value(handler_input, QUERY_SLOT)
        if not utterance:
            return _listen_for_question(handler_input, UNCLEAR)

        said = _normalise(utterance)
        if said in _STOP_PHRASES:
            return _goodbye(handler_input)
        if said in _START_OVER_PHRASES:
            return _start_over(handler_input, self._store)

        attributes = handler_input.attributes_manager.session_attributes

        # A new question supersedes an unfinished one, so a stale answer can't
        # surface later attached to the wrong prompt.
        superseded = attributes.get(PENDING_JOB_KEY)
        if superseded:
            self._store.discard(superseded)
        attributes[ANSWER_JOB_KEY] = None
        attributes[CHUNK_INDEX_KEY] = 0

        history = self._store.load_history(_history_key(handler_input))
        job_id = self._store.submit(utterance, history)
        attributes[PENDING_JOB_KEY] = job_id
        attributes[PENDING_UTTERANCE_KEY] = utterance

        if self._s.progressive_response:
            progressive.send(handler_input, THINKING)

        return _deliver(handler_input, self._store, self._s, self._s.first_wait_s)


class ContinueHandler(AbstractRequestHandler):
    """Speaks the next piece of an answer, or collects one still generating."""

    def __init__(self, store: JobStore, settings: Settings) -> None:
        self._store = store
        self._s = settings

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name("ContinueIntent")(handler_input) or is_intent_name(
            "AMAZON.YesIntent"
        )(handler_input)

    def handle(self, handler_input: HandlerInput):
        attributes = handler_input.attributes_manager.session_attributes

        answer_job = attributes.get(ANSWER_JOB_KEY)
        if answer_job:
            answer = self._store.load_answer(answer_job)
            if answer:
                chunks = split_for_speech(answer, self._s.speech_chunk_chars)
                index = attributes.get(CHUNK_INDEX_KEY) or 0
                if index < len(chunks):
                    return _speak_chunk(handler_input, chunks, index)
            attributes[ANSWER_JOB_KEY] = None

        if attributes.get(PENDING_JOB_KEY):
            return _deliver(handler_input, self._store, self._s, self._s.followup_wait_s)

        return _listen_for_question(handler_input, NOTHING_PENDING)


def _start_over(handler_input: HandlerInput, store: JobStore):
    store.clear_history(_history_key(handler_input))

    attributes = handler_input.attributes_manager.session_attributes
    pending = attributes.get(PENDING_JOB_KEY)
    if pending:
        # Or the abandoned question's answer could still surface later.
        store.discard(pending)
    attributes.update(
        {
            PENDING_JOB_KEY: None,
            PENDING_UTTERANCE_KEY: None,
            ANSWER_JOB_KEY: None,
            CHUNK_INDEX_KEY: 0,
        }
    )
    return _listen_for_question(handler_input, FORGOTTEN)


def _goodbye(handler_input: HandlerInput):
    return handler_input.response_builder.speak(GOODBYE).set_should_end_session(True).response


class StartOverHandler(AbstractRequestHandler):
    """Forget the conversation so far, without ending the session.

    Needed because history now outlives the session. Without an explicit way
    to clear it, one bad exchange would follow the user into every later
    conversation until ``history_ttl_s`` expired.
    """

    def __init__(self, store: JobStore) -> None:
        self._store = store

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name("AMAZON.StartOverIntent")(handler_input)

    def handle(self, handler_input: HandlerInput):
        return _start_over(handler_input, self._store)


class HelpHandler(AbstractRequestHandler):
    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name("AMAZON.HelpIntent")(handler_input)

    def handle(self, handler_input: HandlerInput):
        return _listen_for_question(handler_input, HELP)


class StopHandler(AbstractRequestHandler):
    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name("AMAZON.StopIntent")(handler_input) or is_intent_name(
            "AMAZON.CancelIntent"
        )(handler_input)

    def handle(self, handler_input: HandlerInput):
        return _goodbye(handler_input)


class FallbackHandler(AbstractRequestHandler):
    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name("AMAZON.FallbackIntent")(handler_input)

    def handle(self, handler_input: HandlerInput):
        return _listen_for_question(handler_input, UNCLEAR)


class SessionEndedHandler(AbstractRequestHandler):
    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_request_type("SessionEndedRequest")(handler_input)

    def handle(self, handler_input: HandlerInput):
        # No speech is permitted in response to SessionEndedRequest.
        return handler_input.response_builder.response


class CatchAllExceptionHandler(AbstractExceptionHandler):
    def can_handle(self, handler_input: HandlerInput, exception: Exception) -> bool:
        return True

    def handle(self, handler_input: HandlerInput, exception: Exception):
        log.exception("unhandled error while serving request", exc_info=exception)
        return handler_input.response_builder.speak(ERROR).ask(REPROMPT).response


def build_skill(settings: Settings, store: JobStore):
    builder = SkillBuilder()
    # Setting this makes the SDK reject envelopes from any other skill.
    if settings.skill_id:
        builder.skill_id = settings.skill_id

    builder.add_request_handler(LaunchHandler(store))
    builder.add_request_handler(ChatHandler(store, settings))
    builder.add_request_handler(ContinueHandler(store, settings))
    builder.add_request_handler(StartOverHandler(store))
    builder.add_request_handler(HelpHandler())
    builder.add_request_handler(StopHandler())
    builder.add_request_handler(FallbackHandler())
    builder.add_request_handler(SessionEndedHandler())
    builder.add_exception_handler(CatchAllExceptionHandler())
    return builder.create()
