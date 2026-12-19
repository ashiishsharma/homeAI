"""Alexa intent handlers and the cross-turn state machine.

Alexa is used as speech-to-text and text-to-speech. Every sentence except a
control word (``openers.control``: stop, continue, yes, no, undo, that's
all, help) goes through the Redis queue to the worker, where the model reads
it, with what was just asked, into a reading: the answer to a waiting
question, a place per item, and the requests made (add, use, list, find,
rename, undo, done, help, other). Everything else runs here, synchronously, against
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
import re
import time

from ask_sdk_core.dispatch_components import AbstractExceptionHandler, AbstractRequestHandler
from ask_sdk_core.handler_input import HandlerInput
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.utils import is_request_type
from ask_sdk_model import Intent, IntentConfirmationStatus, Slot, SlotConfirmationStatus
from ask_sdk_model.dialog import ElicitSlotDirective

from . import openers, progressive
from .config import Settings
from .engine import (
    NEW_PLACE,
    WHERE,
    Engine,
    Outcome,
    PartlySaved,
    Pending,
    Question,
    answers_in_words,
    display,
)
from .homebox import HomeboxClient, HomeboxUnavailable
from .jobs import JobStore
from .matching import place_names_for_model, said_in, same_name, sentence_place
from .parsing import INTENTS
from .records import Place
from .speech import clean, join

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
# What a listening turn asks when no follow-up question waits; a reply to
# one is never an answer (the wording check scores it the same way).
OPEN_QUESTIONS = (REPROMPT, NEXT_ADD, NEXT_REMOVE, ANYTHING_ELSE)
NOT_SAVED = "Your last one wasn't saved."
# Homebox went away partway through saving a sentence, and taking back what
# was written failed too. The undo record holds what is still written.
PARTLY_SAVED = (
    "I can't reach the inventory right now, and only part of that was saved. "
    "Once it's back, say undo that, then say it again."
)
NO_ITEMS_LINE = "Sorry, I didn't catch any items in that."
NO_ITEMS = f"{NO_ITEMS_LINE} {REPROMPT}"
# Homebox went away after part of a sentence was saved and read back.
REST_NOT_SAVED = "The rest wasn't saved."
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
# The sentence being worked on has started its own undo record, so what its
# answers and queued requests save adds to it.
STARTED = "started"
# The words of the sentence being worked on, for the note left if the
# session ends before it's saved.
SAID = "said"
# The pending job came back from an earlier session, so "no" drops it.
RESUMED = "resumed"
# The words of a reply to a waiting question while the model reads them, so
# an answer the model missed can still be read by the engine's own rules.
REPLY = "reply"


def _fresh_state() -> dict:
    return {
        PENDING_JOB: None,
        QUESTION: None,
        ASKED: REPROMPT,
        QUEUED: [],
        LAST_PLACE: None,
        SAVED_COUNT: 0,
        UNDO: [],
        STARTED: False,
        SAID: None,
        RESUMED: False,
        REPLY: None,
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


_UNDO_WORDS = frozenset(
    [
        "undo",
        "undone",
        "forget",
        "wrong",
        "incorrect",
        "scratch",
        "cancel",
        "mistake",
        "revert",
        "ignore",
        "delete",
        "erase",
        "oops",
        "galat",
    ]
)
_TAKE_BACK = re.compile(r"\btake (?:\w+ )?back\b")


def _asks_undo(said: str) -> bool:
    """Whether what was said could be asking to undo: it has an undo-like
    word, or "take it back". Not known (empty) counts as yes."""
    text = said.lower()
    return not text.strip() or bool(
        _UNDO_WORDS.intersection(re.findall(r"[a-z]+", text)) or _TAKE_BACK.search(text)
    )


# Words a sentence asking to rename something has; "naam" and "badlo" are
# Hindi ("chilli ka naam green chilli kar do").
_RENAME_WORDS = frozenset(
    [
        "rename",
        "renamed",
        "name",
        "named",
        "naam",
        "call",
        "called",
        "change",
        "changed",
        "correct",
        "corrected",
        "correction",
        "actually",
        "instead",
        "spelling",
        "spelled",
        "spelt",
        "badlo",
        "badal",
    ]
)


def _asks_rename(said: str) -> bool:
    """Whether what was said could be asking to rename something. Not known
    (empty) counts as yes."""
    text = said.lower()
    return not text.strip() or bool(_RENAME_WORDS.intersection(re.findall(r"[a-z]+", text)))


def _requests(reading: dict, said: str = "") -> list[dict]:
    """A reading of ``said``, its requests each made safe to act on.

    The worker has validated them, but a turn must never crash on what a
    model said: anything that isn't a request is skipped, and an unknown
    intent is ``other``. An undo needs a word for one in what was said:
    qwen2.5:7b read "I put the empty suitcase in the attic" as an undo and
    an add, which took back the sentence before. A rename likewise needs a
    word for one, so a misread add can't rename anything.
    """
    out = []
    for data in reading.get("requests") or []:
        if not isinstance(data, dict):
            continue
        intent = str(data.get("intent") or "").strip().lower()
        if intent == "undo" and not _asks_undo(said):
            continue
        if intent == "rename" and not _asks_rename(said):
            continue
        request = {
            "intent": intent if intent in INTENTS else "other",
            "items": [i for i in data.get("items") or [] if isinstance(i, dict)],
            "target": str(data.get("target") or "").strip(),
        }
        out.append(_target_as_place(request))
    return _merged(out)


def _target_as_place(request: dict) -> dict:
    """An add or use whose target isn't one of its items: the target is where
    they are. qwen2.5:7b read "I kept my saree in the storeroom almirah" as
    an add of the saree, with no place, and target "storeroom almirah"."""
    target = request["target"]
    if request["intent"] not in ("add", "use") or not target:
        return request
    if any(same_name(str(data.get("name") or ""), target) for data in request["items"]):
        return request
    items = [
        data if str(data.get("place") or "").strip() else {**data, "place": target}
        for data in request["items"]
    ]
    return {**request, "items": items, "target": ""}


def _unplaced_add(request: dict) -> bool:
    return (
        request["intent"] == "add"
        and bool(request["items"])
        and not any(str(data.get("place") or "").strip() for data in request["items"])
    )


def _merged(requests: list[dict]) -> list[dict]:
    """Back-to-back adds that name no place are one add.

    A model may read "two packets of milk and six eggs" as two adds; as one,
    a single "Where are you keeping the milk and eggs?" covers both. An add
    with a place is left alone, so it is still saved before the next, as said.
    """
    out: list[dict] = []
    for request in requests:
        if out and _unplaced_add(out[-1]) and _unplaced_add(request):
            out[-1] = {**out[-1], "items": out[-1]["items"] + request["items"]}
        else:
            out.append(request)
    return out


def planned_requests(reading: dict, asked: str, answering: bool, said: str) -> list[dict]:
    """The requests the skill acts on in a reading of ``said``.

    While a follow-up question is being answered, they are the reading's
    requests. Otherwise a place given for an item no request names is that
    item put away (or used, after "What else did you use up?"): a model may
    read "I kept the jam in the pantry, and where are the eggs" as a place
    for the jam and a find, and dropping the jam would lose it unsaid. Only
    an item that was said, though: ``said`` empty means not known.

    A reading of nothing but places for items never said, all one place, is
    a listing of it: qwen2.5:7b read "what all is there in the store room"
    as just a place for milk. A listing writes nothing, so a wrong guess
    costs only what is spoken.
    """
    requests = _requests(reading, said)
    if answering:
        return requests
    placed = _placed(reading)
    loose = _loose(placed, _named(requests), said)
    if not loose:
        if not requests:
            return _invented_listing(placed)
        return requests
    intent = "use" if asked == NEXT_REMOVE else "add"
    return [{"intent": intent, "items": loose, "target": ""}, *requests]


def _places_a_waiting_item(q: Question, placed: list[tuple[str, str]]) -> bool:
    """Whether a place is given under the name of an item the where-question
    is still waiting on, which is what ``Engine.answer_places`` acts on."""
    return any(
        place.strip() and not p.place_id and not p.place.strip() and same_name(p.name, name)
        for name, place in placed
        for p in q.items
    )


def _invented_listing(placed: list[tuple[str, str]]) -> list[dict]:
    """A listing of the one place given to items, or nothing if none or several."""
    places = [place.strip() for _, place in placed if place.strip()]
    if not places or any(not same_name(place, places[0]) for place in places):
        return []
    return [{"intent": "list", "items": [], "target": places[0]}]


def needs_place_said(requests: list[dict], said: str) -> bool:
    """Whether the model left an add without a place, and gave no place to
    anything else the sentence asks for, so the sentence itself is looked at."""
    items = [data for r in requests for data in r["items"]]
    return (
        bool(said.strip())
        and any(_unplaced_add(r) for r in requests)
        and not any(str(data.get("place") or "").strip() for data in items)
    )


def with_place_said(requests: list[dict], said: str, places: list[Place]) -> list[dict]:
    """Every add put where the sentence says, if it names one place apart
    from the items and targets (or one name several places share, which
    then gets the which-one question): qwen2.5:7b left "I kept the mixer in
    the kitchen attic" without a place. Otherwise "Where…?" is asked, as
    ever: "I bought a new box" doesn't name the Box, and a sentence naming
    two places leaves the choice to the user."""
    if not needs_place_said(requests, said):
        return requests
    phrase = sentence_place(said, _named(requests), places)
    if not phrase:
        return requests
    return [
        {**r, "items": [{**data, "place": phrase} for data in r["items"]]}
        if r["intent"] == "add"
        else r
        for r in requests
    ]


def _named(requests: list[dict]) -> list[str]:
    """Every item a list of requests names, as an item or a target."""
    names = [str(data.get("name") or "") for r in requests for data in r["items"]]
    return [name for name in names + [r["target"] for r in requests] if name.strip()]


def _loose(placed: list[tuple[str, str]], named: list[str], said: str) -> list[dict]:
    """Items given a place but named nowhere else, as items to act on.

    An item that isn't in what was said is the model's invention: qwen2.5:7b
    read "what all is there in the store room" as a place for milk.
    """
    return [
        {
            "name": item.strip(),
            "quantity": None,
            "unit": "",
            "place": place.strip(),
            "category": "Other",
            "all": False,
        }
        for item, place in placed
        if item.strip()
        and place.strip()
        and not any(same_name(item, n) for n in named)
        and (not said.strip() or said_in(item, said))
    ]


def _placed(reading: dict) -> list[tuple[str, str]]:
    return [
        (str(p.get("item") or ""), str(p.get("place") or ""))
        for p in reading.get("places") or []
        if isinstance(p, dict)
    ]


def _items(request: dict) -> list[Pending]:
    items = [Pending.from_parsed(data) for data in request["items"]]
    return [p for p in items if p.name]


def _writes(requests: list[dict]) -> bool:
    return any(r["intent"] in ("add", "use", "rename") for r in requests)


# What else an answer can ask for, run once its question is settled. An undo
# or an "other" in an answer is noise around the answer, so it is dropped.
_EXTRA_INTENTS = ("add", "use", "rename", "list", "find", "done", "help")


def _extras(q: Question, requests: list[dict]) -> list[dict]:
    """The requests that came with an answer.

    An item the question is about, restated ("put the two butter in the
    fridge"), is the answer, not a new request, so it is dropped: saving it
    again would count it twice.
    """
    waiting = [p.name for p in q.items]
    extra = []
    for request in requests:
        if request["intent"] not in _EXTRA_INTENTS:
            continue
        if request["intent"] == "rename" and q.kind == "rename":
            # "change the one in the fridge to green chilli" restates the
            # rename the which-one question is about; run again, it would
            # rename the other one.
            first = (request["items"] or [{}])[0]
            if any(same_name(str(first.get("name") or ""), name) for name in waiting):
                continue
        if request["intent"] in ("add", "use"):
            items = [
                data
                for data in request["items"]
                if not any(same_name(str(data.get("name") or ""), name) for name in waiting)
            ]
            if not items:
                continue
            request = {**request, "items": items}
        extra.append(request)
    return extra


def _still_unsaved(question: Question, rest: list[dict]) -> str:
    """What a sentence still hasn't saved, once part of it has: "jam and bread"."""
    names = [p.name for p in question.items]
    names += [str(data.get("name") or "") for request in rest for data in request["items"]]
    spoken = [display(name).lower() for name in names if name.strip()]
    return join(list(dict.fromkeys(spoken)))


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
        if kind == openers.YES:
            return self.yes(text)
        if kind == openers.NO:
            return self.no(text)
        q = self.question
        if q is not None:
            return self.during_question(q, kind, text)
        if kind == openers.UNDO:
            return self.undo()
        if kind == openers.CONTINUE:
            return self.carry_on()
        if kind in (openers.DONE, openers.STOP):
            return self.goodbye()
        if kind == openers.HELP:
            return self.help()
        return self.heard(text)

    def during_question(self, q: Question, kind: str, text: str, extra: list[dict] = ()):
        """A control word while a follow-up question is waiting for its answer.

        Yes and no answer "Should I add it?"; to any other question, no drops
        it, with whatever was queued behind it, and yes asks it again. What
        else the answer asked for (``extra``) is never dropped: after a no
        it runs now, and after a yes it waits behind the question.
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
                self.attrs[QUEUED] = []
                if extra:
                    return self.run(list(extra), fresh=False, said=[LEFT_OUT])
                return self.listen(f"{LEFT_OUT} {REPROMPT}")
            if kind == openers.YES:
                self.attrs[QUEUED] = list(self.attrs.get(QUEUED) or []) + list(extra)
                return self.listen(q.prompt)
        return self.answer(q, text, extra)

    # --- through the model -------------------------------------------------------

    def heard(self, sentence: str):
        """Anything but a control word: the model reads it."""
        if self.attrs.get(PENDING_JOB):
            return self.wait(BUSY)
        return self.submit(sentence)

    def submit(self, sentence: str):
        hb = self.engine.hb
        places = place_names_for_model(hb.places())
        items = sorted({item.name for item in hb.items()})
        asked = self.attrs.get(ASKED) or REPROMPT
        self.attrs[PENDING_JOB] = self.store.submit(sentence, asked, places, items)
        if self.question is None:
            self.attrs[SAID] = sentence
        else:
            # A reply to a question keeps the question's own sentence.
            self.attrs[REPLY] = sentence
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
        words = str(self.attrs.get(REPLY) or "")
        self.attrs[REPLY] = None
        if not result.get("ok"):
            log.warning("job %s not understood: %s", job_id, result.get("reason"))
            return self.listen(COULD_NOT)
        reading = result.get("reading")
        reading = reading if isinstance(reading, dict) else {}

        # The result is off the queue now, so a Homebox failure can't be
        # undone by restoring the turn's state: handle it here.
        settled = copy.deepcopy(self.attrs)
        try:
            return self.act(reading, words)
        except PartlySaved as exc:
            log.warning("Homebox failed mid-write applying job %s", job_id, exc_info=True)
            self.attrs.clear()
            self.attrs.update(settled)
            # Only an answer gets here (run handles its own requests), and an
            # answer adds to its sentence's record. The question can't be
            # answered again without saving that part twice, so it goes.
            self.attrs[QUESTION] = None
            self.attrs[QUEUED] = []
            self.attrs[UNDO] = list(settled.get(UNDO) or []) + exc.undo
            return self.listen(PARTLY_SAVED, REPROMPT)
        except HomeboxUnavailable:
            log.warning("Homebox unreachable applying job %s", job_id, exc_info=True)
            self.attrs.clear()
            self.attrs.update(settled)
            q = self.question
            if q is not None:
                # The question stands, so the answer can be said again.
                return self.listen(f"{UNREACHABLE} {q.prompt}")
            asked = self.attrs.get(ASKED) or REPROMPT
            if _writes(planned_requests(reading, asked, False, self._said())):
                return self.listen(f"{UNREACHABLE} {NOT_SAVED}")
            return self.listen(UNREACHABLE, REPROMPT)

    def _said(self) -> str:
        """The sentence being worked on, as said."""
        return str(self.attrs.get(SAID) or "")

    def act(self, reading: dict, words: str = ""):
        q = self.question
        if q is not None:
            return self.act_on_question(q, reading, words)
        # With no question waiting, an answer is the model's invention, and
        # a place counts only for an item no request names.
        asked = self.attrs.get(ASKED) or REPROMPT
        said = self._said()
        requests = planned_requests(reading, asked, False, said)
        if needs_place_said(requests, said):
            requests = with_place_said(requests, said, self.engine.hb.places())
        return self.run(requests)

    def act_on_question(self, q: Question, reading: dict, words: str = ""):
        extra = _extras(q, _requests(reading, words))
        placed = _placed(reading)
        if placed and q.type == WHERE:
            # A place for an item the question isn't about is that item put
            # away too ("in the fridge, and I also got bread for the rack"):
            # dropping it would lose the bread unsaid. Only for a where-
            # question, where places are an answer's own shape.
            loose = _loose(placed, [p.name for p in q.items] + _named(extra), words)
            if loose:
                extra = [{"intent": "add", "items": loose, "target": ""}, *extra]
                names = [data["name"] for data in loose]
                placed = [pair for pair in placed if pair[0].strip() not in names]
        if placed and q.type == WHERE and _places_a_waiting_item(q, placed):
            outcome = self.engine.answer_places(q, placed, self.attrs.get(LAST_PLACE))
            return self.resolved(q, outcome, extra)

        answer = str(reading.get("answer") or "").strip()
        if answer:
            kind = openers.control(answer)
            if kind in (openers.YES, openers.NO):
                # A worded yes or no ("no, leave it") means what the word does.
                return self.during_question(q, kind, answer, extra)
            return self.answer(q, answer, extra)

        # Not an answer. An undo, a done or a help said first is a control
        # word; otherwise every find and listing is answered, an add or use
        # is told to wait, and the question is asked again.
        requests = _requests(reading, words)
        first = requests[0]["intent"] if requests else "other"
        if first == "undo":
            return self.undo()
        if first == "done":
            return self.goodbye()
        if first == "help":
            return self.help()
        if words and not extra and answers_in_words(q, words):
            # The model found no answer and nothing else asked for (at most
            # the question's own item, restated), but the words answer it by
            # the engine's own rules: "same place", "two", "all of it".
            return self.answer(q, words)
        if words and not extra:
            # Nor did the model give a usable answer (a place under another
            # name, "fan" for "old fan"; the item restated as an add), so the
            # words are tried as an answer to which-one, or to "Where…?" when
            # they name a place the household has. Never a new place: that
            # needs an answer the model read. Not when the reply asks for
            # anything else: "milk for the fridge" puts the milk there.
            if q.type == WHERE:
                places = self.engine.hb.places()
                phrase = sentence_place(words, [p.name for p in q.items], places)
                if phrase:
                    return self.answer(q, phrase)
            elif self.engine.picks(q, words):
                return self.answer(q, words)
        lines = []
        finish_first = False
        # The question's own items restated aren't new requests: only extras.
        for request in extra:
            if request["intent"] in ("find", "list"):
                line = self.aside(request)
                if line is None:
                    finish_first = True
                else:
                    lines.append(line)
            elif request["intent"] in ("add", "use", "rename"):
                finish_first = True
        if finish_first:
            lines.append(FINISH_FIRST)
        if not lines:
            lines.append(CAUGHT_NOTHING)
        return self.listen(" ".join([*lines, q.prompt]))

    def aside(self, request: dict) -> str | None:
        """A find's or a listing's answer while a question waits, or None for
        a listing that needs a question of its own: only one can wait."""
        target = request["target"]
        if not target:
            return CAUGHT_NOTHING
        if request["intent"] == "find":
            return self.engine.find(target)
        outcome = self.engine.list_place(target, self.s.list_limit)
        return None if outcome.question is not None else outcome.speech

    def answer(self, q: Question, text: str, extra: list[dict] = ()):
        outcome = self.engine.answer(q, text, self.attrs.get(LAST_PLACE))
        return self.resolved(q, outcome, list(extra))

    def resolved(self, q: Question, outcome: Outcome, extra: list[dict]):
        """An answer's outcome: another question, or the rest of the sentence.

        ``extra`` is what else the answer asked for; it runs after whatever
        was queued behind the question.
        """
        self._record(outcome)
        if q.kind in ("add", "remove", "rename"):
            # An add's, use's or rename's question belongs to a sentence whose record
            # has started, in this session or (resumed) in the one before.
            self.attrs[STARTED] = True
        queued = list(self.attrs.get(QUEUED) or [])
        if outcome.question is not None:
            self.attrs[QUESTION] = outcome.question.to_dict()
            self.attrs[QUEUED] = queued + extra
            return self.listen(outcome.speech, outcome.question.prompt)
        self.attrs[QUESTION] = None
        self.attrs[QUEUED] = []
        follow = {"add": NEXT_ADD, "remove": NEXT_REMOVE}.get(q.kind, ANYTHING_ELSE)
        return self.run(queued + extra, fresh=False, said=[outcome.speech], follow=follow)

    def run(
        self,
        requests: list[dict],
        fresh: bool = True,
        said: list[str] | None = None,
        follow: str | None = None,
    ):
        """A sentence's requests, in order, with no question waiting.

        Each is applied and read back in turn. One that raises a question
        stops there, and the rest wait in ``queued`` until it is answered.
        Undo covers the sentence whole: a new sentence starts a new record
        at its first add, use or rename, and what runs after an answer (``fresh``
        false, ``said`` its read-back) adds to the record of the sentence it
        answered, if that sentence started one (``started``); a sentence
        that so far only listed hasn't. The follow-up is the last add's or
        use's, else "Anything else?" after a find, a listing, a rename or an undo.
        """
        spoken = list(said or [])
        if not requests and not spoken:
            return self.listen(UNCLEAR)
        if fresh:
            self.attrs[STARTED] = False
        # Once anything of the sentence is written, a Homebox failure can't
        # be retried by restoring the turn: say what was saved instead.
        wrote = not fresh
        started = bool(self.attrs.get(STARTED))
        for index, request in enumerate(requests):
            intent, target = request["intent"], request["target"]
            outcome = None
            try:
                if intent in ("add", "use"):
                    items = _items(request)
                    if not items:
                        spoken.append(NO_ITEMS_LINE)
                        continue
                    if not started:
                        self.attrs[UNDO] = []
                        self.attrs[STARTED] = started = True
                    if intent == "add":
                        outcome = self.engine.add(items, self.attrs.get(LAST_PLACE))
                    else:
                        outcome = self.engine.remove(items)
                elif intent == "rename":
                    items = _items(request)
                    if not items:
                        spoken.append(NO_ITEMS_LINE)
                        continue
                    if not target:
                        spoken.append(CAUGHT_NOTHING)
                        continue
                    if not started:
                        self.attrs[UNDO] = []
                        self.attrs[STARTED] = started = True
                    follow = follow or ANYTHING_ELSE
                    items[0].new_name = target
                    outcome = self.engine.rename(items[0])
                elif intent in ("list", "find"):
                    if not target:
                        spoken.append(CAUGHT_NOTHING)
                        continue
                    follow = follow or ANYTHING_ELSE
                    if intent == "find":
                        spoken.append(self.engine.find(target))
                    else:
                        outcome = self.engine.list_place(target, self.s.list_limit)
                elif intent == "undo":
                    spoken.append(self._take_back())
                    wrote = True
                    follow = follow or ANYTHING_ELSE
                elif intent == "done":
                    self.attrs[QUEUED] = []
                    return self.end(" ".join([*spoken, self._goodbye_line()]))
                elif intent == "help":
                    spoken.append(HELP)
                else:
                    spoken.append(OTHER)
            except PartlySaved as exc:
                log.warning("Homebox failed mid-write on request %d", index + 1, exc_info=True)
                self.attrs[UNDO] = list(self.attrs.get(UNDO) or []) + exc.undo
                self.attrs[QUESTION] = None
                self.attrs[QUEUED] = []
                return self.listen(" ".join([*spoken, PARTLY_SAVED]), REPROMPT)
            except HomeboxUnavailable:
                if not wrote:
                    raise
                log.warning("Homebox unreachable on request %d", index + 1, exc_info=True)
                self.attrs[QUESTION] = None
                self.attrs[QUEUED] = []
                return self.listen(" ".join([*spoken, UNREACHABLE, REST_NOT_SAVED]), REPROMPT)

            if outcome is None:
                continue
            self._record(outcome)
            wrote = wrote or bool(outcome.undo)
            if outcome.question is not None:
                rest = requests[index + 1 :]
                self.attrs[QUESTION] = outcome.question.to_dict()
                self.attrs[QUEUED] = rest
                if wrote:
                    self.attrs[SAID] = _still_unsaved(outcome.question, rest)
                return self.listen(" ".join([*spoken, outcome.speech]), outcome.question.prompt)
            spoken.append(outcome.speech)
            if intent == "add":
                follow = NEXT_ADD
            elif intent == "use":
                follow = NEXT_REMOVE

        self.attrs[QUEUED] = []
        follow = follow or REPROMPT
        return self.listen(" ".join([*spoken, follow]), follow)

    def _record(self, outcome: Outcome) -> None:
        self.attrs[UNDO] = list(self.attrs.get(UNDO) or []) + outcome.undo
        self.attrs[SAVED_COUNT] = (self.attrs.get(SAVED_COUNT) or 0) + outcome.saved
        if outcome.last_place_id:
            self.attrs[LAST_PLACE] = outcome.last_place_id

    # --- control words -----------------------------------------------------------

    def _take_back(self) -> str:
        """Undo the last sentence's record; the spoken account of it."""
        record = list(self.attrs.get(UNDO) or [])
        speech = self.engine.undo(record)
        self.attrs[UNDO] = []
        written = sum(1 for op in record if op.get("op") in ("item", "qty"))
        self.attrs[SAVED_COUNT] = max(0, (self.attrs.get(SAVED_COUNT) or 0) - written)
        return speech

    def undo(self):
        dropped = self.attrs.get(QUESTION) is not None
        self.attrs[QUESTION] = None
        self.attrs[QUEUED] = []
        if dropped and not self.attrs.get(UNDO):
            return self.listen(f"{LEFT_OUT} {REPROMPT}")
        speech = self._take_back()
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

    def yes(self, text: str = "yes"):
        # A pending job comes first: with a question waiting it is the
        # answer, still being read, so yes after "say continue" collects it.
        if self.attrs.get(PENDING_JOB):
            return self.deliver(self.s.followup_wait_s)
        q = self.question
        if q is not None:
            return self.during_question(q, openers.YES, text)
        return self.listen(NOTHING_WAITING)

    def no(self, text: str = "no"):
        q = self.question
        if q is not None:
            if self.attrs.get(PENDING_JOB):
                # The answer is still being read; it, not this no, settles
                # the question.
                return self.deliver(self.s.followup_wait_s)
            return self.during_question(q, openers.NO, text)
        if self.attrs.get(RESUMED) and self.attrs.get(PENDING_JOB):
            # "Should I finish it?" -- no: you've been told it wasn't saved.
            self.attrs[PENDING_JOB] = None
            self.attrs[RESUMED] = False
            return self.listen(f"{LEFT_OUT} {REPROMPT}")
        return self.goodbye()

    def help(self):
        q = self.question
        return self.listen(f"{HELP} {q.prompt if q else REPROMPT}")

    def _goodbye_line(self) -> str:
        """The goodbye, never hiding a sentence that wasn't saved."""
        n = self.attrs.get(SAVED_COUNT) or 0
        saved = f"Saved {n} item{'' if n == 1 else 's'}." if n else ""
        if self.attrs.get(PENDING_JOB) or self.attrs.get(QUESTION) or self.attrs.get(QUEUED):
            return f"{saved} {NOT_SAVED} Bye.".strip()
        return f"{saved} Bye." if n else "Okay. Bye."

    def goodbye(self):
        line = self._goodbye_line()
        self.attrs[QUEUED] = []
        return self.end(line)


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

    A job still pending, or a question about an add, use-up or rename,
    with whatever of the sentence was queued behind it. A listing question
    with nothing queued saves nothing, so leaving it loses nothing.
    """
    said = str(attributes.get(SAID) or "").strip()
    job = attributes.get(PENDING_JOB)
    question = attributes.get(QUESTION)
    queued = list(attributes.get(QUEUED) or [])
    if question and question.get("kind") not in ("add", "remove", "rename") and not queued:
        question = None
    if not said or not (job or question):
        return None
    return {
        "said": said[:200],
        "job": job,
        "question": question,
        "queued": queued if question else [],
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
            attributes.update(
                {
                    QUESTION: question,
                    QUEUED: list(note.get("queued") or []),
                    SAID: said,
                    LAST_PLACE: note.get("last_place"),
                }
            )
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
            attributes[QUEUED] = []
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
