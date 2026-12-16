"""The inventory rules: what Home Box does with the items a sentence names.

This is the api side's whole job. The model only reads sentences; every
decision -- defaults, unit conversion, duplicates, which question to ask,
what to write -- is made here, against Homebox.

A sentence is **resolved completely before anything is written**: every
place is matched (or asked about), every duplicate found, every unit clash
settled. Only then are the items saved, together, and read back. So a
sentence abandoned halfway through its questions saves nothing, and one
read-back and one undo record cover it whole.

Questions travel between turns inside Alexa session attributes, so
``Pending`` and ``Question`` serialise to plain dicts.
"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields

from .amounts import parse_number
from .homebox import HomeboxClient
from .matching import match_places, normalise, place_phrase, same_name, split_words
from .records import Item, Place
from .speech import clean, join, number, quantity_phrase, sentence
from .units import canonical, convert, spoken

# Question types.
WHERE = "where"
WHICH_PLACE = "which_place"
NEW_PLACE = "new_place"
CLASH = "clash"
WHICH_ITEM = "which_item"
HOW_MUCH = "how_much"
LIST_WHICH = "list_which"

_YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "please", "please do", "go ahead",
        "add it", "do it", "yes please", "of course", "alright", "all right", "correct"}  # fmt: skip
_NO = {"no", "nope", "nah", "don't", "do not", "no thanks", "no thank you", "not really",
       "don't add it", "cancel"}  # fmt: skip
_SAME_PLACE = {"same place", "same", "same as before", "the same place", "same one", "there",
               "same place as before", "in the same place", "the same"}  # fmt: skip
_ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2}
_LEADING_ARTICLES = {"the", "a", "an", "my", "our"}


@dataclass
class Pending:
    """One item from a sentence, plus what has been resolved about it."""

    name: str
    quantity: float | None = None
    unit: str = ""
    place: str = ""
    category: str = "Other"
    all: bool = False
    # Filled in by resolution and by answers to questions.
    place_id: str | None = None
    target_id: str | None = None
    # How many of the stored unit one said unit is ("2 packets a litre").
    factor: float | None = None
    # For removals: how much was used, already in the stored unit.
    amount: float | None = None

    @classmethod
    def from_parsed(cls, data: dict) -> "Pending":
        return cls(
            name=str(data.get("name") or "").strip(),
            quantity=data.get("quantity"),
            unit=data.get("unit") or "",
            place=data.get("place") or "",
            category=data.get("category") or "Other",
            all=bool(data.get("all")),
        )

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Pending":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class Question:
    type: str
    # "add", "remove" or "list".
    kind: str
    items: list[Pending]
    prompt: str
    # Place ids or item ids to choose between, or the index of the item a
    # CLASH or HOW_MUCH question is about.
    options: list[str] = field(default_factory=list)
    # The spoken place or name being asked about.
    subject: str = ""

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "kind": self.kind,
            "items": [p.to_dict() for p in self.items],
            "prompt": self.prompt,
            "options": list(self.options),
            "subject": self.subject,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Question":
        return cls(
            type=data["type"],
            kind=data["kind"],
            items=[Pending.from_dict(p) for p in data.get("items") or []],
            prompt=data.get("prompt") or "",
            options=list(data.get("options") or []),
            subject=data.get("subject") or "",
        )


@dataclass
class Outcome:
    speech: str
    question: Question | None = None
    # Undo ops for what this step wrote: {"op": "qty", "id", "name",
    # "before", "unit"}, {"op": "item", "id", "name"}, {"op": "place", ...}.
    undo: list[dict] = field(default_factory=list)
    saved: int = 0
    last_place_id: str | None = None


def _ask(question: Question) -> Outcome:
    return Outcome(speech=clean(question.prompt), question=question)


def _said(text: str) -> str:
    return " ".join(split_words(text))


def is_yes(text: str) -> bool:
    return _said(text) in _YES


def is_no(text: str) -> bool:
    return _said(text) in _NO


def display(text: str) -> str:
    """Spoken words without a leading article: "the loft" -> "loft"."""
    words = text.strip().split()
    while words and words[0].lower() in _LEADING_ARTICLES:
        words = words[1:]
    return " ".join(words)


def _unique(values: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen


def choose(said: str, options: list[tuple[str, str]]) -> str | None:
    """Pick one option from a which-one answer.

    ``options`` pairs each id with how it was offered ("the bedroom
    almirah"). An ordinal ("the second one") picks by position; otherwise
    the option sharing the most words with the answer wins, if it is the
    only one that does.
    """
    said_words = split_words(said)
    for word in said_words:
        if word in _ORDINALS and _ORDINALS[word] < len(options):
            return options[_ORDINALS[word]][0]
    if "last" in said_words and options:
        return options[-1][0]

    answer = set(normalise(said).split())
    scores = []
    for option_id, phrase in options:
        offered = set(normalise(phrase).split())
        scores.append((len(answer & offered), option_id))
    best = max((score for score, _ in scores), default=0)
    winners = [option_id for score, option_id in scores if score == best]
    if best > 0 and len(winners) == 1:
        return winners[0]
    return None


class Engine:
    def __init__(self, hb: HomeboxClient) -> None:
        self.hb = hb

    # --- adding ------------------------------------------------------------

    def add(self, items: list[Pending], last_place_id: str | None) -> Outcome:
        places = self.hb.places()

        # 1. Items said without any place.
        homeless = [p for p in items if not p.place_id and not p.place.strip()]
        if homeless:
            names = join([p.name for p in homeless])
            return _ask(Question(WHERE, "add", items, f"Where are you keeping the {names}?"))

        # 2. Each spoken place, once.
        for spoken_place in _unique(p.place for p in items if not p.place_id):
            question = self._resolve_place(items, spoken_place, places, "add")
            if question:
                return _ask(question)

        # 3. Duplicates and their units.
        stock = {item.id: item for item in self.hb.items()}
        units: dict[str, str] = {}
        for index, p in enumerate(items):
            existing = next(
                (
                    i
                    for i in stock.values()
                    if i.parent_id == p.place_id and same_name(i.name, p.name)
                ),
                None,
            )
            p.target_id = existing.id if existing else None
            if existing is None:
                continue
            units[existing.id] = stored = self.hb.unit_of(existing.id)
            if self._added_amount(p, stored) is None:
                return _ask(self._clash(items, index, p, stored))

        return self._commit_add(items, stock, units, places)

    def _resolve_place(
        self, items: list[Pending], spoken_place: str, places: list[Place], kind: str
    ) -> Question | None:
        matches = match_places(spoken_place, places)
        if len(matches) == 1:
            for p in items:
                if not p.place_id and p.place == spoken_place:
                    p.place_id = matches[0].id
            return None
        if matches:
            phrases = [place_phrase(m, places) for m in matches]
            return Question(
                WHICH_PLACE,
                kind,
                items,
                sentence(" or ".join(phrases)) + "?",
                options=[m.id for m in matches],
                subject=spoken_place,
            )
        return Question(
            NEW_PLACE,
            kind,
            items,
            f"I don't have a place called the {display(spoken_place)}. Should I add it?",
            subject=spoken_place,
        )

    @staticmethod
    def _added_amount(p: Pending, stored: str) -> float | None:
        """How much ``p`` adds, in the stored unit, or None on a clash."""
        quantity = p.quantity or 1
        said = canonical(p.unit)
        if not said:
            # No unit said: assume the stored one (and read it back).
            return quantity
        converted = convert(quantity, said, stored)
        if converted is not None:
            return converted
        if p.factor is not None:
            return quantity * p.factor
        return None

    @staticmethod
    def _clash(items: list[Pending], index: int, p: Pending, stored: str) -> Question:
        said = canonical(p.unit)
        name = display(p.name).lower()
        if stored:
            prompt = (
                f"You have {name} in {spoken(stored, 2)}. "
                f"How many {spoken(stored, 2)} is a {spoken(said, 1)}?"
            )
        else:
            prompt = f"You count {name} one by one. How many is a {spoken(said, 1)}?"
        return Question(CLASH, "add", items, prompt, options=[str(index)], subject=p.name)

    def _commit_add(
        self,
        items: list[Pending],
        stock: dict[str, Item],
        units: dict[str, str],
        places: list[Place],
    ) -> Outcome:
        by_id = {place.id: place for place in places}
        undo: list[dict] = []
        new_by_place: dict[str, list[str]] = {}
        # In the order said: (place id, a "now" line), or (place id, None)
        # where that place's new items are read back together.
        lines: list[tuple[str, str | None]] = []

        for p in items:
            name = display(p.name).lower()
            if p.target_id:
                existing = stock[p.target_id]
                stored = units.get(p.target_id, "")
                before = existing.quantity
                existing.quantity = before + (self._added_amount(p, stored) or 0)
                self.hb.set_quantity(existing.id, existing.quantity)
                undo.append(
                    {
                        "op": "qty",
                        "id": existing.id,
                        "name": existing.name.lower(),
                        "before": before,
                        "unit": stored,
                    }
                )
                lines.append((p.place_id, self._now_line(existing, stored)))
            else:
                quantity = p.quantity or 1
                unit = canonical(p.unit)
                new_id = self.hb.create_item(display(p.name), quantity, p.place_id, unit, p.category)
                undo.append({"op": "item", "id": new_id, "name": name})
                if p.place_id not in new_by_place:
                    new_by_place[p.place_id] = []
                    lines.append((p.place_id, None))
                new_by_place[p.place_id].append(quantity_phrase(name, quantity, unit))

        speech = []
        for place_id, line in lines:
            where = place_phrase(by_id[place_id], places) if place_id in by_id else "there"
            if line is None:
                line = f"Saved {join(new_by_place[place_id])}"
            speech.append(f"{line}, in {where}.")

        return Outcome(
            speech=clean(" ".join(speech)),
            undo=undo,
            saved=len(items),
            last_place_id=items[-1].place_id if items else None,
        )

    @staticmethod
    def _now_line(item: Item, unit: str) -> str:
        name = item.name.lower()
        if unit:
            return f"{sentence(name)} is now {number(item.quantity)} {spoken(unit, item.quantity)}"
        return f"You now have {quantity_phrase(name, item.quantity, '')}"

    # --- answers to questions ------------------------------------------------

    def answer(self, question: Question, text: str, last_place_id: str | None) -> Outcome:
        q = question
        items = q.items

        if q.type == WHERE:
            if _said(text) in _SAME_PLACE:
                if not last_place_id:
                    return _ask(q)
                for p in items:
                    if not p.place_id and not p.place.strip():
                        p.place_id = last_place_id
            else:
                for p in items:
                    if not p.place_id and not p.place.strip():
                        p.place = text.strip()
            return self._continue(q, last_place_id)

        if q.type == WHICH_PLACE:
            places = self.hb.places()
            offered = [
                (place.id, place_phrase(place, places)) for place in places if place.id in q.options
            ]
            offered.sort(key=lambda pair: q.options.index(pair[0]))
            chosen = choose(text, offered)
            if chosen is None:
                return _ask(q)
            for p in items:
                if not p.place_id and p.place == q.subject:
                    p.place_id = chosen
            return self._continue(q, last_place_id)

        if q.type == NEW_PLACE:
            if is_yes(text):
                name = sentence(display(q.subject))
                place_id = self.hb.create_place(name, None)
                for p in items:
                    if not p.place_id and p.place == q.subject:
                        p.place_id = place_id
                out = self._continue(q, last_place_id)
                out.undo = [{"op": "place", "id": place_id, "name": name.lower()}] + out.undo
                return out
            if is_no(text):
                stranded = [p for p in items if not p.place_id and p.place == q.subject]
                for p in stranded:
                    p.place = ""
                names = join([display(p.name).lower() for p in stranded])
                return _ask(Question(WHERE, q.kind, items, f"Where should the {names} go, then?"))
            return _ask(q)

        if q.type == CLASH:
            factor = parse_number(text)
            if not factor or factor <= 0:
                return _ask(q)
            items[int(q.options[0])].factor = factor
            return self._continue(q, last_place_id)

        return _ask(q)

    def _continue(self, q: Question, last_place_id: str | None) -> Outcome:
        """Pick up resolution where the question left it."""
        return self.add(q.items, last_place_id)
