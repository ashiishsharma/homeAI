"""Matching spoken names to Homebox items and places.

Homebox's own search needs every word to match and isn't fuzzy, so the
skill fetches the (small) household inventory and matches it here. Matching
ignores case, articles and simple plurals, so "the eggs" matches "Egg".
"""

import re

from .records import Item, Place
from .units import singular_word

_STOPWORDS = {"the", "a", "an", "some", "my", "our", "any", "please"}
_SYNONYMS = {"fridge": "refrigerator", "fridges": "refrigerator"}


def _key(word: str) -> str:
    """A matching key for one word. Both sides go through this, so the key
    only has to be consistent, not pretty: "shoes" and "shoe" both give
    "sho", "tomatoes" and "tomato" both give "tomato"."""
    word = singular_word(word)
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def split_words(text: str) -> list[str]:
    return re.sub(r"[^\w' ]+", " ", text.lower()).split()


def normalise(text: str) -> str:
    return " ".join(_key(w) for w in split_words(text) if w not in _STOPWORDS)


def same_name(a: str, b: str) -> bool:
    key = normalise(a)
    return bool(key) and key == normalise(b)


def find_items(spoken: str, items: list[Item]) -> list[Item]:
    """Exact (normalised) matches; failing those, whole-word containment."""
    said = normalise(spoken)
    if not said:
        return []
    exact = [item for item in items if normalise(item.name) == said]
    if exact:
        return exact

    said_words = set(said.split())
    found = []
    for item in items:
        name_words = set(normalise(item.name).split())
        if name_words and (said_words <= name_words or name_words <= said_words):
            found.append(item)
    return found


def _place_text(spoken: str) -> str:
    words = [_SYNONYMS.get(w, w) for w in split_words(spoken)]
    return " " + normalise(" ".join(words)) + " "


def _contains(text: str, name: str) -> bool:
    key = normalise(name)
    return bool(key) and f" {key} " in text


def _ancestors(place: Place, by_id: dict[str, Place]) -> list[Place]:
    found = []
    parent = by_id.get(place.parent_id) if place.parent_id else None
    while parent is not None and parent not in found:
        found.append(parent)
        parent = by_id.get(parent.parent_id) if parent.parent_id else None
    return found


def match_places(spoken: str, places: list[Place]) -> list[Place]:
    """The places a spoken phrase most plausibly means.

    1. "fridge" means "refrigerator".
    2. Candidates are places whose name appears in the phrase as whole words,
       so filler ("I put them in the fridge") doesn't matter.
    3. A candidate that is an ancestor of another candidate is dropped:
       "kitchen rack" means the rack, not the kitchen.
    4. Each remaining candidate scores one point for every ancestor also
       named ("bedroom almirah"), and the top scorers win. Two places left
       means the phrase is ambiguous.
    """
    text = _place_text(spoken)
    by_id = {place.id: place for place in places}
    candidates = [place for place in places if _contains(text, place.name)]
    if not candidates:
        return []

    ancestor_ids = {a.id for c in candidates for a in _ancestors(c, by_id)}
    candidates = [c for c in candidates if c.id not in ancestor_ids]

    def score(place: Place) -> int:
        return sum(1 for a in _ancestors(place, by_id) if _contains(text, a.name))

    best = max(score(c) for c in candidates)
    return [c for c in candidates if score(c) == best]


def place_phrase(place: Place, places: list[Place]) -> str:
    """ "the refrigerator"; "the bedroom almirah" when the name is shared."""
    name = place.name.lower()
    shared = any(
        other.id != place.id and normalise(other.name) == normalise(place.name)
        for other in places
    )
    if shared and place.parent_id:
        parent = next((p for p in places if p.id == place.parent_id), None)
        if parent is not None:
            return f"the {parent.name.lower()} {name}"
    return f"the {name}"


def descendants(place_id: str, places: list[Place]) -> set[str]:
    """The place and everything nested inside it."""
    found = {place_id}
    changed = True
    while changed:
        changed = False
        for place in places:
            if place.parent_id in found and place.id not in found:
                found.add(place.id)
                changed = True
    return found
