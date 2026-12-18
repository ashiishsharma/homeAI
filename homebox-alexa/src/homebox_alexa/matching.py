"""Matching spoken names to Homebox items and places.

Homebox's own search needs every word to match and isn't fuzzy, so the
skill fetches the (small) household inventory and matches it here. Matching
ignores case, articles and simple plurals, so "the eggs" matches "Egg".
"""

import itertools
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


def said_in(name: str, text: str) -> bool:
    """Every word of a name is among the text's words: "milk" is in "two
    packets of milk", and in nothing that never mentions it."""
    name_words = set(normalise(name).split())
    return bool(name_words) and name_words <= set(normalise(text).split())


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


# A word boundary inside a camel-case name: "StoreRoom", "OpenAlmirah".
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _place_tokens(text: str) -> list[str]:
    """The words of a place phrase or name: camel case split ("StoreRoom" is
    "store room"), "fridge" read as "refrigerator", articles dropped."""
    words = split_words(_CAMEL.sub(" ", text))
    return [_SYNONYMS.get(w, w) for w in words if w not in _STOPWORDS]


def _place_key(name: str) -> str:
    return " ".join(_key(w) for w in _place_tokens(name))


def _spans(tokens: list[str], name: str) -> list[tuple[int, int]]:
    """Where a place's name is said among the tokens, as (start, end).

    Word for word, or with the spaces in it said differently: "storeroom"
    is "Store Room", "bath room" is "Bathroom". Simple plurals don't matter
    either way.
    """
    words = _place_tokens(name)
    if not words:
        return []
    keys = [_key(w) for w in words]
    squashed = _key("".join(words))
    found = []
    for start in range(len(tokens)):
        for end in range(start + 1, len(tokens) + 1):
            run = tokens[start:end]
            if [_key(t) for t in run] == keys or _key("".join(run)) == squashed:
                found.append((start, end))
    return found


def _inside(span: tuple[int, int], other: tuple[int, int]) -> bool:
    return other[0] <= span[0] and span[1] <= other[1] and span != other


def _ancestors(place: Place, by_id: dict[str, Place]) -> list[Place]:
    found = []
    parent = by_id.get(place.parent_id) if place.parent_id else None
    while parent is not None and parent not in found:
        found.append(parent)
        parent = by_id.get(parent.parent_id) if parent.parent_id else None
    return found


def match_places(spoken: str, places: list[Place]) -> list[Place]:
    """The places a spoken phrase most plausibly means.

    1. "fridge" means "refrigerator", and a name matches however its words
       are run together or split: "StoreRoom", "Store Room" and "storeroom"
       are one name.
    2. Candidates are places whose name appears in the phrase as whole words,
       so filler ("I put them in the fridge") doesn't matter.
    3. A name said only as part of a longer name that was said is that
       longer name: "open almirah" is the open almirah, not an almirah.
    4. A candidate that is an ancestor of another candidate is dropped:
       "kitchen rack" means the rack, not the kitchen.
    5. Each remaining candidate scores one point for every ancestor also
       named ("bedroom almirah"), and the top scorers win. Two places left
       means the phrase is ambiguous.
    """
    return _match_tokens(_place_tokens(spoken), places)


def _match_tokens(tokens: list[str], places: list[Place]) -> list[Place]:
    by_id = {place.id: place for place in places}
    spans = {place.id: _spans(tokens, place.name) for place in places}
    candidates = [place for place in places if spans[place.id]]
    if not candidates:
        return []

    def only_inside_longer(place: Place) -> bool:
        others = [s for c in candidates if c.id != place.id for s in spans[c.id]]
        return all(any(_inside(s, o) for o in others) for s in spans[place.id])

    candidates = [c for c in candidates if not only_inside_longer(c)]

    ancestor_ids = {a.id for c in candidates for a in _ancestors(c, by_id)}
    candidates = [c for c in candidates if c.id not in ancestor_ids]

    def score(place: Place) -> int:
        return sum(1 for a in _ancestors(place, by_id) if spans[a.id])

    best = max(score(c) for c in candidates)
    return [c for c in candidates if score(c) == best]


# Stands in for a word left out, so no name is matched across the gap.
_GAP = "\0"


def sentence_place(sentence: str, leave_out: list[str], places: list[Place]) -> str:
    """The place a whole sentence names, as a phrase an add can carry, or "".

    One place is its phrase ("store room almirah"). Several places of one
    name ("the almirah", shared by two bedrooms) are that name, so the
    which-one question is asked. Different places named, or none, are "".
    The names in ``leave_out`` (the items said, what is being found or
    listed) are no place here: "I bought a new box" doesn't name the Box.
    """
    tokens = _place_tokens(sentence)
    for name in leave_out:
        for start, end in _spans(tokens, name):
            tokens[start:end] = [_GAP] * (end - start)
    found = _match_tokens(tokens, places)
    if len(found) == 1:
        return place_phrase(found[0], places).removeprefix("the ")
    if found and len({_place_key(p.name) for p in found}) == 1:
        return _as_words(found[0].name).lower()
    return ""


def phrase_keys(text: str) -> set[str]:
    """The matching keys of a phrase's words, and of each pair of words run
    together, so "the storeroom one" and "the store room attic" share one."""
    words = _place_tokens(text)
    return {_key(w) for w in words} | {_key(a + b) for a, b in itertools.pairwise(words)}


def _as_words(name: str) -> str:
    """A place's name as words: "StoreRoom" is "Store Room"."""
    return _CAMEL.sub(" ", name)


def _told_apart(place: Place, places: list[Place]) -> list[str]:
    """The place's name, after as many parents' names as it takes to tell it
    from every other place of the same name, each as words.

    Two "Top shelf" places in two "Almirah" places are ["Bedroom",
    "Almirah", "Top shelf"] and ["Guest room", "Almirah", "Top shelf"].
    """
    by_id = {p.id: p for p in places}
    key = _place_key(place.name)
    words = [_as_words(place.name)]
    # Each other place with the same name, walked up in step with this one.
    rivals = [p for p in places if p.id != place.id and _place_key(p.name) == key]
    current = place
    while rivals:
        parent = by_id.get(current.parent_id) if current.parent_id else None
        if parent is None:
            break
        words.insert(0, _as_words(parent.name))
        parent_key = _place_key(parent.name)
        rivals = [
            by_id[r.parent_id]
            for r in rivals
            if r.parent_id in by_id and _place_key(by_id[r.parent_id].name) == parent_key
        ]
        current = parent
    return words


def place_phrase(place: Place, places: list[Place]) -> str:
    """ "the refrigerator"; "the bedroom almirah" when the name is shared;
    "the store room" for "StoreRoom"."""
    return "the " + " ".join(_told_apart(place, places)).lower()


def place_names_for_model(places: list[Place]) -> list[str]:
    """The place names the model is told: every name as words, and each
    shared name also with the parents that tell it apart ("Store Room
    Almirah"). The plain shared name stays, so "the almirah" alone can still
    be read as the almirah, and asked about."""
    names = {_as_words(p.name) for p in places}
    names |= {" ".join(_told_apart(p, places)) for p in places}
    return sorted(names)


# Words a place answer can be wrapped in: "I put it in the loft".
_PLACE_PREPOSITIONS = {"in", "on", "inside", "into", "onto", "at", "under", "underneath",
                       "behind", "beside", "near"}  # fmt: skip
_PLACE_LEADS = {"i", "we", "i've", "we've", "i'm", "we're", "i'll", "it", "it's", "they",
                "they're", "put", "kept", "keep", "store", "stored", "placed", "place"}  # fmt: skip


def place_words(spoken: str) -> str:
    """The place in a place answer: "I put it in the loft" -> "the loft".

    Only an answer that opens with a preposition or with "I", "we", "it" or
    a verb is cut, so a place whose own name holds a preposition ("the
    cupboard under the stairs") is left whole.
    """
    words = spoken.strip().split()
    plain = [w.lower().strip(".,!?") for w in words]
    if not plain or (plain[0] not in _PLACE_PREPOSITIONS and plain[0] not in _PLACE_LEADS):
        return spoken.strip()
    for index, word in enumerate(plain):
        if word in _PLACE_PREPOSITIONS and index + 1 < len(words):
            return " ".join(words[index + 1 :])
    return spoken.strip()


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
