"""Reading one sentence on the worker: what it answers and what it asks for.

Every sentence the user says, apart from a few exact control words, comes
here with what the assistant last asked. The model returns one "reading":
the answer to that question, if the sentence is one, and the requests it
makes, in the order said. Every rule about what to do with them -- defaults,
unit conversion, which questions to ask, what to write -- lives in the api's
engine, so the model is never trusted to decide anything.

The reply is requested as strict JSON schema, but not every engine honours
that, so it is also validated here; anything that doesn't fit is a failure
("I couldn't work that out just now"), never a guess.
"""

import json
import logging
import re
import time

from pydantic import BaseModel, ValidationError, field_validator

from .deadline import Deadline
from .llm_client import LLMClient

log = logging.getLogger(__name__)

CATEGORIES = ("Groceries", "Tools", "Clothes", "Jewellery", "Household", "Other")

_ITEM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "quantity", "unit", "place", "category", "all"],
    "properties": {
        "name": {"type": "string"},
        "quantity": {"type": ["number", "null"]},
        "unit": {"type": "string"},
        "place": {"type": "string"},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "all": {"type": "boolean"},
    },
}

INTENTS = ("add", "use", "list", "find", "undo", "done", "help", "other")

_REQUEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["intent", "items", "target"],
    "properties": {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "items": {"type": "array", "items": _ITEM_SCHEMA},
        "target": {"type": "string"},
    },
}

_PLACED_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["item", "place"],
    "properties": {"item": {"type": "string"}, "place": {"type": "string"}},
}

RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "home_box_reading",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["answer", "places", "requests"],
            "properties": {
                "answer": {"type": "string"},
                "places": {"type": "array", "items": _PLACED_SCHEMA},
                "requests": {"type": "array", "items": _REQUEST_SCHEMA},
            },
        },
    },
}

# Kept identical between requests: only the place and item lists at its end
# vary, and only when the household changes, so Ollama can reuse its cached
# prompt prefix. The question asked and the sentence go in the user message.
_INSTRUCTIONS = """\
You read what someone says to a voice assistant that keeps track of what is \
stored in their house. You are told what the assistant last asked them. \
Reply with JSON only, in this shape: {"answer": ..., "places": [...], \
"requests": [...]}.

Four questions are open questions, not follow-ups: "What did you put away, \
use up, or want to find?", "What else did you buy?", "What else did you use \
up?" and "Anything else?". After one of them, answer is "" and places is [], \
and everything they said is requests, even when it names a place. Any other \
question is a follow-up about what they said before, and their reply \
answers it.

answer: after a follow-up question, the answer in plain words: a place, \
"same place", one of the options offered, a number, an amount with its unit, \
"all" when all of it is gone, or "yes" or "no" however it is worded. \
Otherwise "".
places: only when the question was "Where are you keeping ...?" about several \
items and they gave different places: one {"item": ..., "place": ...} per \
item. Otherwise [].
requests: everything else they ask for, in the order said. An answer is never \
a request: never repeat the items a follow-up question was about as a \
request, even when the reply names them. Things bought, used or put away \
together are one request with several items, and a place said with an item \
is that item's place, never a request of its own. Each request is \
{"intent": ..., "items": [...], "target": ...} with intent one of:
- add: they bought, got, put away, kept or stored something.
- use: they used some of something, or all of it: finished, used up, gave \
away, threw away, removed, ran out of. Set "all" true when all of it is gone.
- list: they ask what is in a place. target: the place.
- find: they ask where something is, whether there is any, or how much is \
left. target: the item.
- undo: take back the last thing saved ("forget that", "that was wrong").
- done: they have finished talking ("I'm good", "that's it for now").
- help: they ask what they can say.
- other: anything else, including wishes like "I need milk".
items is [] and target is "" when the intent doesn't use them.

For each item:
- name: the item's plain name as said, without any amount or unit, for \
example "milk", "eggs", "drill".
- quantity: the amount as a number, or null when no amount was said. "a" or \
"an" means 1, "a dozen" means 12, "half a kilo" means 0.5 with unit "kg".
- unit: the unit said, such as "kg", "g", "l", "ml", "packet", "bottle", \
"box"; "" when there is none.
- place: where it is or was kept, or "" when no place was said. A place said \
once for several items ("both in the fridge") applies to each of them.
- category: one of Groceries, Tools, Clothes, Jewellery, Household, Other.
- all: true only when all of the item is gone. Otherwise false.

Use the household's exact place and item names below when the same thing is \
meant under another name: "fridge" means "Refrigerator", "dahi" means \
"Curd". Never for something merely similar: "drill bits" is not "Drill".

Examples (asked / said -> reading):
- "Anything else?" / "what all I have in my kitchen" -> {"answer": "", \
"places": [], "requests": [{"intent": "list", "items": [], "target": "kitchen"}]}
- "What else did you buy?" / "kept two packets of milk in fridge" -> a single \
add request: milk, quantity 2, unit "packet", place the fridge's name.
- "Anything else?" / "where did I keep the drill" -> a single find request, \
target "drill".
- "Where are you keeping the butter?" / "in the fridge I think" -> \
{"answer": "Refrigerator", "places": [], "requests": []}
- "Where are you keeping the milk and eggs?" / "milk in the fridge, eggs in \
the pantry" -> {"answer": "", "places": [{"item": "milk", "place": \
"Refrigerator"}, {"item": "eggs", "place": "Pantry"}], "requests": []}
- "Where are you keeping the honey?" / "where I put the last one" -> \
{"answer": "same place", "places": [], "requests": []}
- "I don't have a place called the shed. Should I add it?" / "nah, leave \
it" -> {"answer": "no", "places": [], "requests": []}
- "You have oil in bottles. How many bottles is a litre?" / "I'd say one" -> \
{"answer": "1", "places": [], "requests": []}
- "How much sugar did you use?" / "I used around 300 grams of sugar" -> \
{"answer": "300 g", "places": [], "requests": []}
- "How much ghee did you use?" / "finished the whole jar" -> {"answer": \
"all", "places": [], "requests": []}
- "What did you put away, use up, or want to find?" / "I put the honey in the \
pantry, and where's the hammer" -> two requests: add honey with place the \
pantry's name, then find, target "hammer". answer is "", places is [].
- "What else did you buy?" / "three onions and a bag of potatoes" -> a single \
add request with two items.
- "Anything else?" / "got a bottle of oil, put it on the kitchen rack" -> a \
single add request: oil, place the kitchen rack's name.
- "Anything else?" / "I finished the milk and bought two new packets" -> two \
requests: use milk with all true, then add milk, quantity 2, unit "packet".
- "Anything else?" / "do we have any atta left" -> a single find request, \
target "atta".
- "Anything else?" / "I need to buy milk" -> a single request with intent \
"other".

The household's places are: """

_ITEMS_LEAD = "\nThe household's items are: "


class ParsedItem(BaseModel):
    name: str
    quantity: float | None = None
    unit: str = ""
    place: str = ""
    category: str = "Other"
    all: bool = False

    @field_validator("name", "unit", "place", "category", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value:
            raise ValueError("an item needs a name")
        return value

    @field_validator("quantity")
    @classmethod
    def _positive(cls, value: float | None) -> float | None:
        # Zero or a negative amount is never something said; treat it as
        # "no amount" and let the engine's defaults apply.
        return value if value is not None and value > 0 else None

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: str) -> str:
        for category in CATEGORIES:
            if value.lower() == category.lower():
                return category
        return "Other"


class PlacedItem(BaseModel):
    item: str
    place: str


class Request(BaseModel):
    intent: str
    items: list[ParsedItem] = []
    target: str = ""

    @field_validator("intent", mode="before")
    @classmethod
    def _known_intent(cls, value):
        said = value.strip().lower() if isinstance(value, str) else ""
        return said if said in INTENTS else "other"

    @field_validator("target", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("items", mode="before")
    @classmethod
    def _named_only(cls, value):
        # A model sometimes pads a request with an empty item ({"name": ""}).
        # It names nothing, so it is dropped rather than failing the whole
        # reading. An item with no name field at all is still off-schema.
        if not isinstance(value, list):
            return value
        return [
            data
            for data in value
            if not (isinstance(data, dict) and isinstance(data.get("name"), str))
            or data["name"].strip()
        ]


class Reading(BaseModel):
    answer: str = ""
    places: list[PlacedItem] = []
    requests: list[Request] = []

    @field_validator("answer", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value


_FENCE = re.compile(r"^```[a-zA-Z]*\s*(.*?)\s*```$", re.DOTALL)


def _listed(names: list[str]) -> str:
    unique = sorted(set(names), key=str.lower)
    return "; ".join(unique) if unique else "(none yet)"


def build_messages(sentence: str, asked: str, places: list[str], items: list[str]) -> list[dict]:
    system = _INSTRUCTIONS + _listed(places) + "." + _ITEMS_LEAD + _listed(items) + "."
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f'The assistant asked: "{asked}"\nThey said: "{sentence}"'},
    ]


def read_reply(text: str) -> Reading | None:
    """The validated reading, or None when the reply doesn't fit the schema."""
    stripped = text.strip()
    fenced = _FENCE.match(stripped)
    if fenced:
        stripped = fenced.group(1)
    try:
        data = json.loads(stripped)
        if not isinstance(data, dict) or not {"answer", "places", "requests"} <= data.keys():
            return None
        return Reading.model_validate(data)
    except (json.JSONDecodeError, ValidationError, TypeError):
        return None


def read_sentence(
    client: LLMClient,
    sentence: str,
    asked: str,
    places: list[str],
    items: list[str],
    deadline: Deadline,
) -> dict:
    started = time.monotonic()
    messages = build_messages(sentence, asked, places, items)
    done = client.complete(messages, RESPONSE_FORMAT, deadline)
    seconds = round(time.monotonic() - started, 2)
    result = {
        "ok": False,
        "reading": {},
        "routed_via": done.routed_via,
        "reason": done.reason,
        "fallback_trail": done.fallback_trail,
        "model_seconds": float(seconds),
    }
    if done.failed:
        return result

    reading = read_reply(done.text)
    if reading is None:
        log.warning("off-schema reply from %s: %r", done.routed_via or "?", done.text[:200])
        result["reason"] = "off-schema"
        return result

    result.update(ok=True, reading=reading.model_dump())
    return result
