"""Alexa intent handlers and the cross-turn state machine.

Alexa is used as speech-to-text and text-to-speech. Every sentence except a
control word (``openers.control``: stop, continue, yes, no, undo, that's
all, help) goes through the Redis queue to the worker, where the model reads
it, with what was just asked, into a reading: the answer to a waiting
question, a place per item, and the requests made (add, use, list, find,
undo, done, help, other). Everything else runs here, synchronously, against
Homebox: the inventory rules, the follow-up questions, finding, listing and
undo.

Every turn that waits for the user's next sentence elicits AnswerIntent's
free-text slot, so the reply is taken whole, however it is worded. Turns
waiting for "continue" (STILL_WORKING, BUSY) do not elicit, or "continue"
would be heard as a new sentence. A one-shot intent ("ask home box where
the ghee is") rebuilds its sentence from a fixed opening and its slot
(``OPENINGS``) and goes to the model like any other.

The cross-turn state lives in session attributes, as small values:

- ``pending_job``: a job still on the queue;
- ``question``: a follow-up question waiting for its answer;
- ``asked``: what the last listening turn asked, sent with the next sentence;
- ``queued``: requests waiting behind a question;
- ``last_place``: for "same place";
- ``saved_count``: for the goodbye;
- ``undo``: what the last sentence wrote;
- ``said``, ``resumed``: for a sentence left unsaved.

A new sentence never replaces a pending one (BUSY): the pending job may be
something you bought, and dropping it would lose it without telling you.
"""

import copy
import logging
import time

from ask_sdk_core.dispatch_components import AbstractExceptionHandler, AbstractRequestHandler
from ask_sdk_core.handler_input import HandlerInput
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.utils import is_request_type
from ask_sdk_model import Intent, IntentConfirmationStatus, Slot, SlotConfirmationStatus
from ask_sdk_model.dialog import ElicitSlotDirective

from . import openers, progressive
from .config import Settings
from .engine import NEW_PLACE, WHERE, Engine, Outcome, PartlySaved, Pending, Question
from .homebox import HomeboxClient, HomeboxUnavailable
from .jobs import JobStore
from .parsing import INTENTS
from .speech import clean

log = logging.getLogger(__name__)

# The clock, for how old a note of something unsaved is.
_now = time.time

# Spoken lines fixed by the spec.
WELCOME = "Home Box here. What did you put away, use up, or want to find?"
STILL_WORKING = "Still working on that. Say continue when you're ready."
BUSY = "I'm still working on your last one. Say continue first."
NOTHING_WAITING = "There's nothing waiting. What did you put away, use up, or want to find?"
COULD_NOT = "I couldn't work that out just now. Try again in a moment."
UNREACHABLE = "I can't reach the inventory right now."
ONE_MOMENT = "One moment."

REPROMPT = "What did you put away, use up, or want to find?"
NEXT_ADD = "What else did you buy?"
NEXT_REMOVE = "What else did you use up?"
ANYTHING_ELSE = "Anything else?"
NOT_SAVED = "Your last one wasn't saved."
# Homebox went away partway through saving a sentence, and taking back what
# was written failed too. The undo record holds what is still written.
PARTLY_SAVED = (
    "I can't reach the inventory right now, and only part of that was saved. "
    "Once it's back, say undo that, then say it again."
)
NO_ITEMS = f"Sorry, I didn't catch any items in that. {REPROMPT}"
CAUGHT_NOTHING = "Sorry, I didn't catch that."
UNCLEAR = f"{CAUGHT_NOTHING} {REPROMPT}"
LEFT_OUT = "Okay, I've left that out."
FINISH_FIRST = "Let's finish this first."
OTHER = "Sorry, I can only keep track of what's stored in the house."
# The next launch after a session ended with something unsaved.
LEFT_UNSAVED = "Home Box here. Your last one wasn't saved: {said}."
FINISH_IT = "Should I finish it?"
SAY_IT_AGAIN = "If you still want it, say it again."
HELP = (
    "Tell me what you put away, like: I bought two packets of milk, in the fridge. "
    "Or what you used up, like: I finished the eggs. "
    "You can ask what's in a place, or where something is. "
    "Say undo that to take back the last one, and stop when you're done."
)
ERROR = "Sorry, something went wrong on my end. Try again in a moment."

# Must match alexa/interaction-model.json; test_interaction_model.py pins it.
ADD_INTENT = "AddIntent"
USE_INTENT = "UseIntent"
USE_UP_INTENT = "UseUpIntent"
LIST_INTENT = "ListPlaceIntent"
FIND_INTENT = "FindIntent"
UNDO_INTENT = "UndoIntent"
CONTINUE_INTENT = "ContinueIntent"
ANSWER_INTENT = "AnswerIntent"
TEXT_SLOT = "text"
PLACE_SLOT = "place"
ITEM_SLOT = "item"

# A one-shot intent's sentence: its fixed opening, then its slot. Alexa hands
# over only the words after the carrier phrase, and the model reads the
# sentence whole.
OPENINGS = {
    ADD_INTENT: (TEXT_SLOT, "I put away"),
    USE_INTENT: (TEXT_SLOT, "I used"),
    USE_UP_INTENT: (TEXT_SLOT, "I finished"),
    LIST_INTENT: (PLACE_SLOT, "what's in"),
    FIND_INTENT: (ITEM_SLOT, "where is"),
}

_STOP_INTENTS = frozenset({"AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.NavigateHomeIntent"})
HANDLED_INTENTS = frozenset(
    {
        ADD_INTENT,
        USE_INTENT,
        USE_UP_INTENT,
        LIST_INTENT,
        FIND_INTENT,
        UNDO_INTENT,
        CONTINUE_INTENT,
        ANSWER_INTENT,
        "AMAZON.YesIntent",
        "AMAZON.NoIntent",
        "AMAZON.HelpIntent",
        "AMAZON.FallbackIntent",
    }
    | _STOP_INTENTS
)

# Session attribute keys.
PENDING_JOB = "pending_job"
QUESTION = "question"
# What the last listening turn asked; it goes to the model with the next
# sentence, so "the fridge" is read as an answer to "Where…?".
ASKED = "asked"
# Requests from one sentence waiting behind a question it raised.
QUEUED = "queued"
LAST_PLACE = "last_place"
SAVED_COUNT = "saved_count"
UNDO = "undo"
# The words of the sentence being worked on, for the note left if the
# session ends before it's saved.
SAID = "said"
# The pending job came back from an earlier session, so "no" drops it.
RESUMED = "resumed"


def _fresh_state() -> dict:
    return {
        PENDING_JOB: None,
        QUESTION: None,
        ASKED: REPROMPT,
        QUEUED: [],
        LAST_PLACE: None,
        SAVED_COUNT: 0,
        UNDO: [],
        SAID: None,
        RESUMED: False,
    }


def _slot_value(handler_input: HandlerInput, name: str) -> str | None:
    """Read a slot from either envelope shape.

    Current Alexa requests carry the transcript in ``slotValue``; older ones
    only set ``value``. Both are accepted so a change on Amazon's side can't
    silently turn every sentence into "I didn't catch that".
    """
    intent = getattr(handler_input.request_envelope.request, "intent", None)
    slots = getattr(intent, "slots", None) or {}
    slot = slots.get(name)
    if slot is None:
        return None
    slot_value = getattr(slot, "slot_value", None)
    value = getattr(slot_value, "value", None) or getattr(slot, "value", None)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _requests(reading: dict) -> list[dict]:
    """A reading's requests, each made safe to act on.

    The worker has validated them, but a turn must never crash on what a
    model said: anything that isn't a request is skipped, and an unknown
    intent is ``other``.
    """
    out = []
    for data in reading.get("requests") or []:
        if not isinstance(data, dict):
            continue
        intent = str(data.get("intent") or "").strip().lower()
        out.append(
            {
                "intent": intent if intent in INTENTS else "other",
                "items": [i for i in data.get("items") or [] if isinstance(i, dict)],
                "target": str(data.get("target") or "").strip(),
            }
        )
    return out


def _placed(reading: dict) -> list[tuple[str, str]]:
    return [
        (str(p.get("item") or ""), str(p.get("place") or ""))
        for p in reading.get("places") or []
        if isinstance(p, dict)
    ]


def _items(request: dict) -> list[Pending]:
    items = [Pending.from_parsed(data) for data in request["items"]]
    return [p for p in items if p.name]


def _writes(reading: dict) -> bool:
    return any(r["intent"] in ("add", "use") for r in _requests(reading))


def _listen(handler_input: HandlerInput, speech: str, reprompt: str):
    """Speak, then take the user's next sentence whole as AnswerIntent's text.

    Eliciting is what lets a bare sentence through: Amazon allows a bare
    SearchQuery utterance only as the answer to a slot elicitation. It is
    legal from any request, LaunchRequest included, because
    ``updated_intent`` names the intent to switch to.

    The reprompt is what the next sentence answers, so it is kept (``asked``)
    and sent to the model with it.
    """
    handler_input.attributes_manager.session_attributes[ASKED] = reprompt
    elicit = ElicitSlotDirective(
        slot_to_elicit=TEXT_SLOT,
        updated_intent=Intent(
            name=ANSWER_INTENT,
            confirmation_status=IntentConfirmationStatus.NONE,
            slots={
                TEXT_SLOT: Slot(name=TEXT_SLOT, confirmation_status=SlotConfirmationStatus.NONE)
            },
        ),
    )
    return handler_input.response_builder.speak(speech).ask(reprompt).add_directive(elicit).response


class _Turn:
    """One intent request: the session state plus everything it can do."""

    def __init__(
        self, handler_input: HandlerInput, settings: Settings, store: JobStore, engine: Engine
    ) -> None:
        self.hi = handler_input
        self.s = settings
        self.store = store
        self.engine = engine
        self.attrs = handler_input.attributes_manager.session_attributes
        # A one-shot invocation ("ask home box where the ghee is") arrives
        # with no LaunchRequest before it, so no state yet.
        for key, value in _fresh_state().items():
            self.attrs.setdefault(key, value)

    # --- responses -----------------------------------------------------------

    @property
    def question(self) -> Question | None:
        data = self.attrs.get(QUESTION)
        return Question.from_dict(data) if data else None

    def listen(self, speech: str, reprompt: str | None = None):
        if reprompt is None:
            q = self.question
            reprompt = q.prompt if q else REPROMPT
        return _listen(self.hi, speech, reprompt)

    def wait(self, speech: str):
        """Speak without eliciting: the next thing expected is "continue"."""
        return self.hi.response_builder.speak(speech).ask(speech).response

    def end(self, speech: str):
        return self.hi.response_builder.speak(speech).set_should_end_session(True).response

    def unclear(self):
        q = self.question
        return self.listen(f"{CAUGHT_NOTHING} {q.prompt}" if q else UNCLEAR)

    # --- dispatch --------------------------------------------------------------

    def dispatch(self, name: str):
        if name in OPENINGS:
            slot, opening = OPENINGS[name]
            value = _slot_value(self.hi, slot)
            return self.heard(f"{opening} {value}") if value else self.unclear()
        if name == UNDO_INTENT:
            return self.undo()
        if name == CONTINUE_INTENT:
            return self.carry_on()
        if name == ANSWER_INTENT:
            return self.free_text(_slot_value(self.hi, TEXT_SLOT))
        if name == "AMAZON.YesIntent":
            return self.yes()
        if name == "AMAZON.NoIntent":
            return self.no()
        if name in _STOP_INTENTS:
            return self.goodbye()
        if name == "AMAZON.HelpIntent":
            return self.help()
        return self.unclear()

    def free_text(self, text: str | None):
        if not text:
            return self.unclear()
        kind = openers.control(text)
        if kind is None:
            return self.heard(text)
        q = self.question
        if q is not None:
            return self.during_question(q, kind, text)
        if kind == openers.UNDO:
            return self.undo()
        if kind == openers.CONTINUE:
            return self.carry_on()
        if kind == openers.YES:
            return self.yes()
        if kind == openers.NO:
            return self.no()
        if kind in (openers.DONE, openers.STOP):
            return self.goodbye()
        if kind == openers.HELP:
            return self.help()
        return self.heard(text)

    def during_question(self, q: Question, kind: str, text: str):
        """A control word while a follow-up question is waiting for its answer.

        Yes and no answer "Should I add it?"; to any other question, no drops
        it and yes asks it again.
        """
        if kind in (openers.STOP, openers.DONE):
            return self.goodbye()
        if kind == openers.UNDO:
            return self.undo()
        if kind == openers.CONTINUE:
            return self.carry_on()
        if kind == openers.HELP:
            return self.help()
        if q.type != NEW_PLACE:
            if kind == openers.NO:
                self.attrs[QUESTION] = None
                return self.listen(f"{LEFT_OUT} {REPROMPT}")
            if kind == openers.YES:
                return self.listen(q.prompt)
        return self.answer(q, text)

    # --- through the model -------------------------------------------------------

    def heard(self, sentence: str):
        """Anything but a control word: the model reads it."""
        if self.attrs.get(PENDING_JOB):
            return self.wait(BUSY)
        return self.submit(sentence)

    def submit(self, sentence: str):
        hb = self.engine.hb
        places = sorted({place.name for place in hb.places()})
        items = sorted({item.name for item in hb.items()})
        asked = self.attrs.get(ASKED) or REPROMPT
        self.attrs[PENDING_JOB] = self.store.submit(sentence, asked, places, items)
        if self.question is None:
            # A reply to a question keeps the question's own sentence.
            self.attrs[SAID] = sentence
        return self.deliver(self.s.first_wait_s, filler=True)

    def _collect(self, job_id: str, wait_s: float, filler: bool) -> dict | None:
        if not (filler and self.s.progressive_response):
            return self.store.collect(job_id, wait_s)
        first = min(self.s.progressive_after_s, wait_s)
        result = self.store.collect(job_id, first)
        if result is None:
            progressive.send(self.hi, ONE_MOMENT)
            result = self.store.collect(job_id, wait_s - first)
        return result

    def deliver(self, wait_s: float, filler: bool = False):
        """Wait briefly for the pending reading, or defer it to "continue".

        "One moment" is said only if the model is slow to answer.
        """
        job_id = self.attrs.get(PENDING_JOB)
        result = self._collect(job_id, wait_s, filler) if job_id else None
        if result is None:
            # Not an error: the job is still running and the session stays
            # open, so "continue" picks it up.
            return self.wait(STILL_WORKING)

        self.attrs[PENDING_JOB] = None
        self.attrs[RESUMED] = False
        if not result.get("ok"):
            log.warning("job %s not understood: %s", job_id, result.get("reason"))
            return self.listen(COULD_NOT)
        reading = result.get("reading")
        reading = reading if isinstance(reading, dict) else {}

        # The result is off the queue now, so a Homebox failure can't be
        # undone by restoring the turn's state: handle it here.
        settled = copy.deepcopy(self.attrs)
        try:
            return self.act(reading)
        except PartlySaved as exc:
            log.warning("Homebox failed mid-write applying job %s", job_id, exc_info=True)
            self.attrs.clear()
            self.attrs.update(settled)
            # An answer adds to its sentence's record; a new sentence starts one.
            record = list(settled.get(UNDO) or []) if settled.get(QUESTION) else []
            self.attrs[QUESTION] = None
            self.attrs[UNDO] = record + exc.undo
            return self.listen(PARTLY_SAVED, REPROMPT)
        except HomeboxUnavailable:
            log.warning("Homebox unreachable applying job %s", job_id, exc_info=True)
            self.attrs.clear()
            self.attrs.update(settled)
            q = self.question
            if q is not None:
                # The question stands, so the answer can be said again.
                return self.listen(f"{UNREACHABLE} {q.prompt}")
            if _writes(reading):
                return self.listen(f"{UNREACHABLE} {NOT_SAVED}")
            return self.listen(UNREACHABLE, REPROMPT)

    def act(self, reading: dict):
        q = self.question
        if q is not None:
            return self.act_on_question(q, reading)
        # With no question waiting, an answer or places are the model's
        # invention: only the requests count.
        return self.run(_requests(reading))

    def act_on_question(self, q: Question, reading: dict):
        placed = _placed(reading)
        if placed and q.type == WHERE:
            outcome = self.engine.answer_places(q, placed, self.attrs.get(LAST_PLACE))
            return self.apply(outcome, q.kind, fresh=False)

        answer = str(reading.get("answer") or "").strip()
        if answer:
            kind = openers.control(answer)
            if kind in (openers.YES, openers.NO):
                # A worded yes or no ("no, leave it") means what the word does.
                return self.during_question(q, kind, answer)
            return self.answer(q, answer)

        requests = _requests(reading)
        first = requests[0] if requests else {"intent": "other", "target": ""}
        intent = first["intent"]
        if intent == "find":
            return self.find(first["target"])
        if intent == "list":
            return self.list_place(first["target"])
        if intent == "undo":
            return self.undo()
        if intent == "done":
            return self.goodbye()
        if intent == "help":
            return self.help()
        if intent in ("add", "use"):
            return self.listen(f"{FINISH_FIRST} {q.prompt}")
        return self.listen(f"{CAUGHT_NOTHING} {q.prompt}")

    def run(self, requests: list[dict]):
        """A sentence's requests, with no question waiting."""
        if not requests:
            return self.listen(UNCLEAR)
        request = requests[0]
        intent = request["intent"]
        if intent in ("add", "use"):
            items = _items(request)
            if not items:
                return self.listen(NO_ITEMS)
            if intent == "add":
                outcome = self.engine.add(items, self.attrs.get(LAST_PLACE))
                return self.apply(outcome, "add", fresh=True)
            return self.apply(self.engine.remove(items), "remove", fresh=True)
        if intent == "list":
            return self.list_place(request["target"])
        if intent == "find":
            return self.find(request["target"])
        if intent == "undo":
            return self.undo()
        if intent == "done":
            return self.goodbye()
        if intent == "help":
            return self.help()
        return self.listen(f"{OTHER} {REPROMPT}")

    # --- applying an outcome -----------------------------------------------------

    def answer(self, q: Question, text: str):
        outcome = self.engine.answer(q, text, self.attrs.get(LAST_PLACE))
        return self.apply(outcome, q.kind, fresh=False)

    def apply(self, outcome: Outcome, kind: str, fresh: bool):
        """Record what an outcome wrote, then speak it.

        A new sentence starts a new undo record; each answer to its questions
        adds to it, so undo covers the sentence whole.
        """
        record = [] if fresh else list(self.attrs.get(UNDO) or [])
        self.attrs[UNDO] = record + outcome.undo
        self.attrs[SAVED_COUNT] = (self.attrs.get(SAVED_COUNT) or 0) + outcome.saved
        if outcome.last_place_id:
            self.attrs[LAST_PLACE] = outcome.last_place_id

        if outcome.question is not None:
            self.attrs[QUESTION] = outcome.question.to_dict()
            return self.listen(outcome.speech, outcome.question.prompt)

        self.attrs[QUESTION] = None
        if kind == "add":
            follow = NEXT_ADD
        elif kind == "remove":
            follow = NEXT_REMOVE
        else:
            follow = ANYTHING_ELSE
        return self.listen(f"{outcome.speech} {follow}", follow)

    # --- everything that skips the model ---------------------------------------

    def find(self, name: str | None):
        if not name:
            return self.unclear()
        speech = self.engine.find(name)
        q = self.question
        if q is not None:
            return self.listen(f"{speech} {q.prompt}")
        return self.listen(f"{speech} {ANYTHING_ELSE}", ANYTHING_ELSE)

    def list_place(self, place: str | None):
        if not place:
            return self.unclear()
        outcome = self.engine.list_place(place, self.s.list_limit)
        q = self.question
        if q is not None:
            # Only one question can wait at a time.
            if outcome.question is not None:
                return self.listen(f"{FINISH_FIRST} {q.prompt}")
            return self.listen(f"{outcome.speech} {q.prompt}")
        return self.apply(outcome, "list", fresh=False)

    def undo(self):
        dropped = self.attrs.get(QUESTION) is not None
        record = list(self.attrs.get(UNDO) or [])
        self.attrs[QUESTION] = None
        self.attrs[UNDO] = []
        if dropped and not record:
            return self.listen(f"{LEFT_OUT} {REPROMPT}")

        speech = self.engine.undo(record)
        written = sum(1 for op in record if op.get("op") in ("item", "qty"))
        self.attrs[SAVED_COUNT] = max(0, (self.attrs.get(SAVED_COUNT) or 0) - written)
        if dropped:
            speech = f"{LEFT_OUT} {speech}"
        return self.listen(f"{speech} {ANYTHING_ELSE}", ANYTHING_ELSE)

    def carry_on(self):
        # A pending job comes first: with a question waiting, it is the
        # answer, still being read.
        if self.attrs.get(PENDING_JOB):
            return self.deliver(self.s.followup_wait_s)
        q = self.question
        if q is not None:
            return self.listen(q.prompt)
        return self.listen(NOTHING_WAITING)

    def yes(self):
        # A question waiting for its answer wins, then a pending job.
        q = self.question
        if q is not None:
            return self.during_question(q, openers.YES, "yes")
        if self.attrs.get(PENDING_JOB):
            return self.deliver(self.s.followup_wait_s)
        return self.listen(NOTHING_WAITING)

    def no(self):
        q = self.question
        if q is not None:
            return self.during_question(q, openers.NO, "no")
        if self.attrs.get(RESUMED) and self.attrs.get(PENDING_JOB):
            # "Should I finish it?" -- no: you've been told it wasn't saved.
            self.attrs[PENDING_JOB] = None
            self.attrs[RESUMED] = False
            return self.listen(f"{LEFT_OUT} {REPROMPT}")
        return self.goodbye()

    def help(self):
        q = self.question
        return self.listen(f"{HELP} {q.prompt if q else REPROMPT}")

    def goodbye(self):
        """End the session, never hiding a sentence that wasn't saved."""
        n = self.attrs.get(SAVED_COUNT) or 0
        saved = f"Saved {n} item{'' if n == 1 else 's'}." if n else ""
        if self.attrs.get(PENDING_JOB) or self.attrs.get(QUESTION):
            return self.end(f"{saved} {NOT_SAVED} Bye.".strip())
        return self.end(f"{saved} Bye." if n else "Okay. Bye.")


def _user_id(handler_input: HandlerInput) -> str | None:
    envelope = handler_input.request_envelope
    system = getattr(envelope.context, "system", None) if envelope.context else None
    for holder in (system, envelope.session):
        user = getattr(holder, "user", None)
        if user is not None and user.user_id:
            return user.user_id
    return None


def _unsaved_note(attributes: dict) -> dict | None:
    """What a session is leaving unsaved, or None.

    A job still pending, or a question about an add or use-up
    sentence. A listing question saves nothing, so leaving it loses nothing.
    """
    said = str(attributes.get(SAID) or "").strip()
    job = attributes.get(PENDING_JOB)
    question = attributes.get(QUESTION)
    if question and question.get("kind") not in ("add", "remove"):
        question = None
    if not said or not (job or question):
        return None
    return {
        "said": said[:200],
        "job": job,
        "question": question,
        "last_place": attributes.get(LAST_PLACE),
        "at": _now(),
    }


def _resume(handler_input: HandlerInput, settings: Settings, store: JobStore, note: dict):
    """The launch after a session ended with something unsaved.

    Within ``result_ttl_s`` the sentence can be finished: a question is
    asked again, and a parse job is offered ("Should I finish it?") if its
    result is waiting or may still come. After that, or if the job never
    answered, the launch only says what wasn't saved.
    """
    attributes = handler_input.attributes_manager.session_attributes
    said = str(note.get("said") or "").strip()
    told = LEFT_UNSAVED.format(said=clean(said).rstrip(".!? "))
    try:
        age = _now() - float(note.get("at") or 0)
        fresh = age <= settings.result_ttl_s
        question = note.get("question")
        job = note.get("job")
        if fresh and question:
            prompt = Question.from_dict(question).prompt
            attributes.update({QUESTION: question, SAID: said, LAST_PLACE: note.get("last_place")})
            return _listen(handler_input, f"{told} {prompt}", prompt)
        if fresh and job and (store.has_result(job) or age < settings.job_budget_s):
            attributes.update(
                {
                    PENDING_JOB: job,
                    SAID: said,
                    LAST_PLACE: note.get("last_place"),
                    RESUMED: True,
                }
            )
            # Like STILL_WORKING, this waits for yes, no or continue, so it
            # doesn't elicit.
            return (
                handler_input.response_builder.speak(f"{told} {FINISH_IT}").ask(FINISH_IT).response
            )
    except (KeyError, TypeError, ValueError):
        log.warning("couldn't pick up a malformed note of an unsaved sentence", exc_info=True)
        attributes.update(_fresh_state())
    return _listen(handler_input, f"{told} {SAY_IT_AGAIN}", REPROMPT)


class LaunchHandler(AbstractRequestHandler):
    def __init__(self, settings: Settings, store: JobStore) -> None:
        self._s = settings
        self._store = store

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_request_type("LaunchRequest")(handler_input)

    def handle(self, handler_input: HandlerInput):
        handler_input.attributes_manager.session_attributes.update(_fresh_state())
        user = _user_id(handler_input)
        note = self._store.take_unsaved(user) if user else None
        if note and note.get("said"):
            return _resume(handler_input, self._s, self._store, note)
        return _listen(handler_input, WELCOME, REPROMPT)


class TurnHandler(AbstractRequestHandler):
    """Every intent, through one state machine."""

    def __init__(self, settings: Settings, store: JobStore, engine: Engine) -> None:
        self._s = settings
        self._store = store
        self._engine = engine

    def can_handle(self, handler_input: HandlerInput) -> bool:
        if not is_request_type("IntentRequest")(handler_input):
            return False
        return handler_input.request_envelope.request.intent.name in HANDLED_INTENTS

    def handle(self, handler_input: HandlerInput):
        attributes = handler_input.attributes_manager.session_attributes
        before = copy.deepcopy(attributes)
        name = handler_input.request_envelope.request.intent.name
        try:
            return _Turn(handler_input, self._s, self._store, self._engine).dispatch(name)
        except PartlySaved as exc:
            # Answering a question wrote part of the sentence and couldn't
            # take it back. The question can't be answered again without
            # saving that part twice, so it goes, and "undo that" can take
            # back what is written.
            log.warning("Homebox failed mid-write during %s", name, exc_info=True)
            attributes.clear()
            attributes.update(before)
            attributes[QUESTION] = None
            attributes[UNDO] = list(before.get(UNDO) or []) + exc.undo
            return _listen(handler_input, PARTLY_SAVED, REPROMPT)
        except HomeboxUnavailable:
            # Leave the conversation exactly where it was, question included,
            # so the same answer works once Homebox is back.
            log.warning("Homebox unreachable during %s", name, exc_info=True)
            attributes.clear()
            attributes.update(before)
            data = before.get(QUESTION)
            prompt = Question.from_dict(data).prompt if data else REPROMPT
            speech = f"{UNREACHABLE} {prompt}" if data else UNREACHABLE
            return _listen(handler_input, speech, prompt)


class SessionEndedHandler(AbstractRequestHandler):
    """Alexa ended the session, not the skill: nobody answered the reprompt,
    the user went elsewhere, or an error. Whatever was unsaved is noted for
    the next launch, because nobody heard "wasn't saved" this time."""

    def __init__(self, store: JobStore) -> None:
        self._store = store

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_request_type("SessionEndedRequest")(handler_input)

    def handle(self, handler_input: HandlerInput):
        try:
            note = _unsaved_note(handler_input.attributes_manager.session_attributes or {})
            user = _user_id(handler_input)
            if note and user:
                self._store.remember_unsaved(user, note)
                log.info("session ended with an unsaved sentence; noted for the next launch")
        except Exception:
            # Nothing can be spoken here, and the session is over either way.
            log.exception("couldn't note what a session left unsaved")
        # No speech is permitted in response to SessionEndedRequest.
        return handler_input.response_builder.response


class CatchAllExceptionHandler(AbstractExceptionHandler):
    def can_handle(self, handler_input: HandlerInput, exception: Exception) -> bool:
        return True

    def handle(self, handler_input: HandlerInput, exception: Exception):
        log.exception("unhandled error while serving request", exc_info=exception)
        return handler_input.response_builder.speak(ERROR).ask(REPROMPT).response


def build_skill(settings: Settings, store: JobStore, hb: HomeboxClient):
    builder = SkillBuilder()
    # Setting this makes the SDK reject envelopes from any other skill.
    if settings.skill_id:
        builder.skill_id = settings.skill_id

    builder.add_request_handler(LaunchHandler(settings, store))
    builder.add_request_handler(TurnHandler(settings, store, Engine(hb)))
    builder.add_request_handler(SessionEndedHandler(store))
    builder.add_exception_handler(CatchAllExceptionHandler())
    return builder.create()
