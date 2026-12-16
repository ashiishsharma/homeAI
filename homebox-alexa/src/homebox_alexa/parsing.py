"""Turning one add or use-up sentence into structured items, on the worker.

The model only reads the sentence. Every rule about what to do with the
items -- defaults, unit conversion, which questions to ask -- lives in the
api's engine, so the model is never trusted to decide anything.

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

RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "home_box_items",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["items"],
            "properties": {"items": {"type": "array", "items": _ITEM_SCHEMA}},
        },
    },
}

# Kept identical between requests (only the place list varies, and only when
# the household changes), so Ollama can reuse its cached prompt prefix.
_INSTRUCTIONS = """\
You read one sentence from someone keeping track of what is stored in their \
house, and list every item it mentions. Reply with JSON only, in this shape: \
{"items": [{"name": ..., "quantity": ..., "unit": ..., "place": ..., \
"category": ..., "all": ...}]}.

For each item:
- name: the item's plain name as said, without any amount or unit, for \
example "milk", "eggs", "drill".
- quantity: the amount as a number, or null when no amount was said. "a" or \
"an" means 1, "a dozen" means 12, "half a kilo" means 0.5 with unit "kg".
- unit: the unit said, such as "kg", "g", "l", "ml", "packet", "bottle", \
"box"; "" when there is none.
- place: where it is or was kept. When it matches one of the household's \
places below, use that place's exact name ("fridge" means "Refrigerator"). \
Otherwise use the words said, or "" when no place was said. A place said \
once for several items ("both in the fridge") applies to each of them.
- category: one of Groceries, Tools, Clothes, Jewellery, Household, Other.
- all: true only when the sentence says the whole item is gone: finished, \
out of, remove, gave away, threw away, used up. Otherwise false.

The household's places are: """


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


class _Reply(BaseModel):
    items: list[ParsedItem]


_KIND_LABELS = {
    "add": "Adding",
    "remove": "Removing",
    "remove_all": "Removing all of it",
}

_FENCE = re.compile(r"^```[a-zA-Z]*\s*(.*?)\s*```$", re.DOTALL)


def build_messages(kind: str, sentence: str, places: list[str]) -> list[dict]:
    names = sorted(set(places), key=str.lower)
    system = _INSTRUCTIONS + ("; ".join(names) if names else "(none yet)") + "."
    label = _KIND_LABELS.get(kind, "Adding")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f"{label}: {sentence}"},
    ]


def read_reply(text: str) -> list[ParsedItem] | None:
    """The validated items, or None when the reply doesn't fit the schema."""
    stripped = text.strip()
    fenced = _FENCE.match(stripped)
    if fenced:
        stripped = fenced.group(1)
    try:
        return _Reply.model_validate(json.loads(stripped)).items
    except (json.JSONDecodeError, ValidationError, TypeError):
        return None


def parse_sentence(
    client: LLMClient, kind: str, sentence: str, places: list[str], deadline: Deadline
) -> dict:
    started = time.monotonic()
    done = client.complete(build_messages(kind, sentence, places), RESPONSE_FORMAT, deadline)
    seconds = round(time.monotonic() - started, 2)
    result = {
        "ok": False,
        "items": [],
        "routed_via": done.routed_via,
        "reason": done.reason,
        "fallback_trail": done.fallback_trail,
        "model_seconds": float(seconds),
    }
    if done.failed:
        return result

    items = read_reply(done.text)
    if items is None:
        log.warning("off-schema reply from %s: %r", done.routed_via or "?", done.text[:200])
        result["reason"] = "off-schema"
        return result

    result.update(ok=True, items=[item.model_dump() for item in items])
    return result
