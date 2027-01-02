"""The inventory rules: what Home Box AI integration does with the items a sentence names.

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

from .amounts import parse_amount, parse_number
from .homebox import HomeboxClient, HomeboxUnavailable
from .matching import (
    descendants,
    find_items,
    match_places,
    normalise,
    phrase_keys,
    place_phrase,
    place_words,
    same_name,
    split_words,
)
from .records import Item, Place
from .speech import clean, join, number, quantity_phrase, sentence
from .units import canonical, convert, is_measure, spoken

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


class PartlySaved(HomeboxUnavailable):
    """Homebox failed partway through a write, and taking back what had
    already been written failed too. ``undo`` holds what is still written,
    as undo ops, so "undo that" can finish the job once Homebox is back."""

    def __init__(self, undo: list[dict]) -> None:
        super().__init__(f"Homebox failed mid-write; {len(undo)} write(s) left in place")
        self.undo = undo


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
    # In the stored unit: for a removal how much was used, for a set the
    # new total.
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
    # "add", "remove", "set" or "list".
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


# A reply to "Should I add it?" that starts with one of these and has none of
# the other ("no, don't add it", "yeah, go ahead"). Only for that answer:
# control words stay exact, so "no, put it in the attic" still reaches the
# model.
_LEADING_YES = {"yes", "yeah", "yep", "yup", "sure"}
_LEADING_NO = {"no", "nope", "nah"}


def _replied_yes(text: str) -> bool:
    words = split_words(text)
    leads = bool(words) and words[0] in _LEADING_YES and not _LEADING_NO & set(words)
    return is_yes(text) or leads


def _replied_no(text: str) -> bool:
    words = split_words(text)
    leads = bool(words) and words[0] in _LEADING_NO and not _LEADING_YES & set(words)
    return is_no(text) or leads


def answers_in_words(question: "Question", text: str) -> bool:
    """Whether these words alone answer the question, by ``Engine.answer``'s rules.

    For a model that read nothing in a reply: "same place", yes or no, a
    number for a unit clash, an amount for "How much…?". A which-one
    question isn't covered (``Engine.picks`` needs Homebox), and a where-
    question only by "same place", because ``answer`` takes any other words
    as the name of a place; the skill tries those words only when they name
    a place the household has (``matching.sentence_place``).
    """
    if question.type == WHERE:
        return _said(text) in _SAME_PLACE
    if question.type == NEW_PLACE:
        return _replied_yes(text) or _replied_no(text)
    if question.type == CLASH:
        factor = parse_number(text)
        return bool(factor and factor > 0)
    if question.type == HOW_MUCH:
        return parse_amount(text) is not None
    return False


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
    only one that does. Words run together count as the same words, so
    "the storeroom one" picks "the store room attic".
    """
    said_words = split_words(said)
    for word in said_words:
        if word in _ORDINALS and _ORDINALS[word] < len(options):
            return options[_ORDINALS[word]][0]
    if "last" in said_words and options:
        return options[-1][0]

    answer = phrase_keys(said)
    scores = []
    for option_id, phrase in options:
        scores.append((len(answer & phrase_keys(phrase)), option_id))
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

        # 3. The same thing said twice for one place is one item.
        items[:] = self._merged(items)

        # 4. Duplicates and their units.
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

    @staticmethod
    def _merged(items: list[Pending]) -> list[Pending]:
        """ "a loaf of bread and two more bread for the rack" is 3 bread."""
        merged: list[Pending] = []
        for p in items:
            twin = next(
                (
                    m
                    for m in merged
                    if m.place_id == p.place_id
                    and same_name(m.name, p.name)
                    and canonical(m.unit) == canonical(p.unit)
                ),
                None,
            )
            if twin is None:
                merged.append(p)
            else:
                twin.quantity = (twin.quantity or 1) + (p.quantity or 1)
        return merged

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
            f"I don't have a place called the {display(place_words(spoken_place))}. "
            "Should I add it?",
            subject=spoken_place,
        )

    @classmethod
    def _added_amount(cls, p: Pending, stored: str) -> float | None:
        """How much ``p`` adds, in the stored unit, or None on a clash."""
        return cls._in_stored_unit(p.quantity or 1, p, stored)

    @staticmethod
    def _in_stored_unit(quantity: float, p: Pending, stored: str) -> float | None:
        """``quantity`` of ``p``'s unit in the stored unit, or None on a clash."""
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
    def _clash(
        items: list[Pending], index: int, p: Pending, stored: str, kind: str = "add"
    ) -> Question:
        said = canonical(p.unit)
        name = display(p.name).lower()
        if stored:
            prompt = (
                f"You have {name} in {spoken(stored, 2)}. "
                f"How many {spoken(stored, 2)} is a {spoken(said, 1)}?"
            )
        else:
            prompt = f"You count {name} one by one. How many is a {spoken(said, 1)}?"
        return Question(CLASH, kind, items, prompt, options=[str(index)], subject=p.name)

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

        try:
            self._write_adds(items, stock, units, undo, new_by_place, lines)
        except HomeboxUnavailable:
            self._rollback(undo)
            raise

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

    def _write_adds(
        self,
        items: list[Pending],
        stock: dict[str, Item],
        units: dict[str, str],
        undo: list[dict],
        new_by_place: dict[str, list[str]],
        lines: list[tuple[str, str | None]],
    ) -> None:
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
                new_id = self.hb.create_item(
                    display(p.name), quantity, p.place_id, unit, p.category
                )
                undo.append({"op": "item", "id": new_id, "name": name})
                if p.place_id not in new_by_place:
                    new_by_place[p.place_id] = []
                    lines.append((p.place_id, None))
                new_by_place[p.place_id].append(quantity_phrase(name, quantity, unit))

    def _reverse(self, op: dict) -> None:
        if op["op"] == "qty":
            self.hb.set_quantity(op["id"], op["before"])
        else:
            self.hb.delete(op["id"])

    def _rollback(self, written: list[dict]) -> None:
        """Take back what a failed commit wrote, newest first.

        Homebox failing mid-sentence is most likely Homebox going away, so
        the take-back can fail too. Whatever is still written is raised as
        ``PartlySaved``, for the undo record.
        """
        left: list[dict] = []
        for op in reversed(written):
            try:
                self._reverse(op)
            except HomeboxUnavailable:
                left.insert(0, op)
        if left:
            raise PartlySaved(left)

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
            chosen = choose(text, self._offered(q, self.hb.places()))
            if chosen is None:
                return _ask(q)
            for p in items:
                if not p.place_id and p.place == q.subject:
                    p.place_id = chosen
            return self._continue(q, last_place_id)

        if q.type == NEW_PLACE:
            if _replied_yes(text):
                name = sentence(display(place_words(q.subject)))
                place_id = self.hb.create_place(name, None)
                place_op = {"op": "place", "id": place_id, "name": name.lower()}
                for p in items:
                    if not p.place_id and p.place == q.subject:
                        p.place_id = place_id
                try:
                    out = self._continue(q, last_place_id)
                except PartlySaved as exc:
                    exc.undo.insert(0, place_op)
                    raise
                except HomeboxUnavailable:
                    # Nothing else was written; take the place back too, so
                    # saying yes again doesn't make a second one.
                    self._rollback([place_op])
                    raise
                out.undo = [place_op] + out.undo
                return out
            if _replied_no(text):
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

        if q.type == WHICH_ITEM:
            chosen = choose(text, self._offered(q, self.hb.places()))
            if chosen is None:
                return _ask(q)
            items[int(q.subject)].target_id = chosen
            return self._continue(q, last_place_id)

        if q.type == HOW_MUCH:
            p = items[int(q.options[0])]
            amount = parse_amount(text)
            if amount is None:
                return _ask(q)
            if amount.everything:
                if q.kind == "set":
                    # "All of it" is no count.
                    return _ask(q)
                p.all = True
                return self._continue(q, last_place_id)
            stored = self.hb.unit_of(p.target_id)
            unit = amount.unit
            if unit and same_name(unit, p.name):
                # "39 eggs": the item's own name is no unit.
                unit = ""
            used = amount.quantity if not unit else convert(amount.quantity, unit, stored)
            if used is None:
                name = display(p.name).lower()
                if q.kind == "set":
                    q.prompt = self._how_many_now(name, stored, again=True)
                else:
                    q.prompt = f"How much {name} did you use, in {spoken(stored, 2)}?"
                return _ask(q)
            p.amount = used
            return self._continue(q, last_place_id)

        if q.type == LIST_WHICH:
            places = self.hb.places()
            chosen = choose(text, self._offered(q, places))
            if chosen is None:
                return _ask(q)
            place = next(p for p in places if p.id == chosen)
            return Outcome(speech=self._listing(place, places, int(q.subject or 12)))

        return _ask(q)

    def _offered(self, q: Question, places: list[Place]) -> list[tuple[str, str]]:
        """A which-one question's options, as (id, how each was offered)."""
        if q.type in (WHICH_PLACE, LIST_WHICH):
            offered = [(p.id, place_phrase(p, places)) for p in places if p.id in q.options]
            offered.sort(key=lambda pair: q.options.index(pair[0]))
            return offered
        if q.type == WHICH_ITEM:
            stock = {i.id: i for i in self.hb.items()}
            return self._item_choices([stock[i] for i in q.options if i in stock], places)
        return []

    def picks(self, q: Question, text: str) -> bool:
        """Whether these words pick one option of a which-one question: for
        a model that read nothing in "the guest room one"."""
        if q.type not in (WHICH_PLACE, WHICH_ITEM, LIST_WHICH):
            return False
        return choose(text, self._offered(q, self.hb.places())) is not None

    def answer_places(
        self, question: Question, placed: list[tuple[str, str]], last_place_id: str | None
    ) -> Outcome:
        """A where-question answered with a place per item.

        "Milk in the fridge, eggs in the pantry": each pair places the first
        waiting item of that name. Anything left unplaced is asked about
        again by resolution; if nothing matched, the question stands.
        """
        q = question
        if q.type != WHERE:
            return _ask(q)
        matched = False
        for spoken_name, spoken_place in placed:
            if not spoken_place.strip():
                continue
            for p in q.items:
                if not p.place_id and not p.place.strip() and same_name(p.name, spoken_name):
                    p.place = spoken_place.strip()
                    matched = True
                    break
        if not matched:
            return _ask(q)
        return self._continue(q, last_place_id)

    def _continue(self, q: Question, last_place_id: str | None) -> Outcome:
        """Pick up resolution where the question left it."""
        if q.kind == "remove":
            return self.remove(q.items)
        if q.kind == "set":
            return self.set_count(q.items, last_place_id)
        return self.add(q.items, last_place_id)

    # --- using up ------------------------------------------------------------

    def remove(self, items: list[Pending]) -> Outcome:
        places = self.hb.places()
        stock = {item.id: item for item in self.hb.items()}
        units: dict[str, str] = {}

        for index, p in enumerate(items):
            question = self._target_question(items, index, p, stock, places, "remove")
            if question is not None:
                return _ask(question)
            if not p.target_id:
                continue

            units[p.target_id] = stored = self.hb.unit_of(p.target_id)
            if p.all and p.quantity is not None and p.amount is None:
                # A number said is what was used, even when the model also
                # set "all": "used up 128 eggs" out of 167 leaves 39.
                p.all = False
            if p.all or p.amount is not None:
                continue
            if p.quantity is None:
                if is_measure(stored):
                    name = display(p.name).lower()
                    return _ask(
                        Question(
                            HOW_MUCH,
                            "remove",
                            items,
                            f"How much {name} did you use?",
                            options=[str(index)],
                            subject=p.name,
                        )
                    )
                p.amount = 1
                continue
            used = self._added_amount(p, stored)
            if used is None:
                return _ask(self._clash(items, index, p, stored, kind="remove"))
            p.amount = used

        return self._commit_remove(items, stock, units, places)

    def _target_question(
        self,
        items: list[Pending],
        index: int,
        p: Pending,
        stock: dict[str, Item],
        places: list[Place],
        kind: str,
    ) -> Question | None:
        """Find the stored item ``p`` means, narrowed by the place said, or
        ask which one when several match. ``target_id`` "" means "looked for
        and not found"."""
        if p.target_id is not None:
            return None
        matches = find_items(p.name, list(stock.values()))
        if p.place.strip() and matches:
            within = set()
            for place in match_places(p.place, places):
                within |= descendants(place.id, places)
            narrowed = [m for m in matches if m.parent_id in within]
            matches = narrowed or matches
        if not matches:
            p.target_id = ""
            return None
        if len(matches) > 1:
            return Question(
                WHICH_ITEM,
                kind,
                items,
                self._which_item_prompt(p.name, matches, places),
                options=[m.id for m in matches],
                subject=str(index),
            )
        p.target_id = matches[0].id
        return None

    def _commit_remove(
        self,
        items: list[Pending],
        stock: dict[str, Item],
        units: dict[str, str],
        places: list[Place],
    ) -> Outcome:
        undo: list[dict] = []
        lines: list[str] = []
        try:
            saved = self._write_removals(items, stock, units, places, undo, lines)
        except HomeboxUnavailable:
            self._rollback(undo)
            raise
        return Outcome(speech=clean(" ".join(lines)), undo=undo, saved=saved)

    def _write_removals(
        self,
        items: list[Pending],
        stock: dict[str, Item],
        units: dict[str, str],
        places: list[Place],
        undo: list[dict],
        lines: list[str],
    ) -> int:
        saved = 0
        for p in items:
            if not p.target_id:
                lines.append(f"I don't have any {display(p.name).lower()} recorded.")
                continue
            item = stock[p.target_id]
            stored = units.get(item.id, "")
            name = item.name.lower()
            before = item.quantity
            used = before if p.all else (p.amount or 0)
            item.quantity = max(0.0, before - used)
            self.hb.set_quantity(item.id, item.quantity)
            undo.append(
                {"op": "qty", "id": item.id, "name": name, "before": before, "unit": stored}
            )
            saved += 1
            where = self._where(item, places)
            if item.quantity > 0:
                lines.append(
                    f"You have {quantity_phrase(name, item.quantity, stored)} left, in {where}."
                )
            elif used > before:
                had = quantity_phrase(name, before, stored)
                lines.append(f"You only had {had}, so there's none left. It was in {where}.")
            else:
                lines.append(f"There's no {name} left. It was in {where}.")
        return saved

    # --- setting a count -----------------------------------------------------

    def set_count(self, items: list[Pending], last_place_id: str | None) -> Outcome:
        """ "I have 39 eggs now": each item's count becomes the number said.

        Items are found as for using up, and units follow the adding rules.
        With no number, it asks how many there are now. If none of the items
        is recorded and each has a count above zero, they're added instead,
        as if put away, which may ask where.
        """
        places = self.hb.places()
        stock = {item.id: item for item in self.hb.items()}
        for index, p in enumerate(items):
            question = self._target_question(items, index, p, stock, places, "set")
            if question is not None:
                return _ask(question)
        if items and not any(p.target_id for p in items) and all(p.quantity for p in items):
            for p in items:
                p.target_id = None
            return self.add(items, last_place_id)

        units: dict[str, str] = {}
        for index, p in enumerate(items):
            if not p.target_id:
                continue
            units[p.target_id] = stored = self.hb.unit_of(p.target_id)
            if p.amount is not None:
                continue
            if p.quantity is None:
                prompt = self._how_many_now(display(p.name).lower(), stored)
                return _ask(
                    Question(HOW_MUCH, "set", items, prompt, options=[str(index)], subject=p.name)
                )
            total = self._in_stored_unit(p.quantity, p, stored)
            if total is None:
                return _ask(self._clash(items, index, p, stored, kind="set"))
            p.amount = total

        undo: list[dict] = []
        lines: list[str] = []
        try:
            saved = self._write_sets(items, stock, units, places, undo, lines)
        except HomeboxUnavailable:
            self._rollback(undo)
            raise
        return Outcome(speech=clean(" ".join(lines)), undo=undo, saved=saved)

    @staticmethod
    def _how_many_now(name: str, stored: str, again: bool = False) -> str:
        """ "How many eggs do you have now?"; asked again after an answer in
        a unit that doesn't convert, it names the stored unit."""
        if is_measure(stored):
            unit = f", in {spoken(stored, 2)}" if again else ""
            return f"How much {name} do you have now{unit}?"
        if stored:
            return f"How many {spoken(stored, 2)} of {name} do you have now?"
        return f"How many {name} do you have now?"

    def _write_sets(
        self,
        items: list[Pending],
        stock: dict[str, Item],
        units: dict[str, str],
        places: list[Place],
        undo: list[dict],
        lines: list[str],
    ) -> int:
        saved = 0
        for p in items:
            if not p.target_id:
                lines.append(f"I don't have any {display(p.name).lower()} recorded.")
                continue
            item = stock[p.target_id]
            stored = units.get(item.id, "")
            name = item.name.lower()
            before = item.quantity
            item.quantity = max(0.0, p.amount or 0.0)
            self.hb.set_quantity(item.id, item.quantity)
            undo.append(
                {"op": "qty", "id": item.id, "name": name, "before": before, "unit": stored}
            )
            saved += 1
            where = self._where(item, places)
            if item.quantity > 0:
                lines.append(f"{self._now_line(item, stored)}, in {where}.")
            else:
                lines.append(f"There's no {name} left. It was in {where}.")
        return saved

    @staticmethod
    def _where(item: Item, places: list[Place]) -> str:
        place = next((p for p in places if p.id == item.parent_id), None)
        return place_phrase(place, places) if place else "an unknown place"

    @classmethod
    def _item_choices(cls, matches: list[Item], places: list[Place]) -> list[tuple[str, str]]:
        """What tells the items in a which-one question apart: the place
        when the names agree, the name and place when they don't."""
        if len({normalise(m.name) for m in matches}) == 1:
            return [(m.id, cls._where(m, places)) for m in matches]
        return [(m.id, f"the {m.name.lower()} in {cls._where(m, places)}") for m in matches]

    @classmethod
    def _which_item_prompt(cls, said: str, matches: list[Item], places: list[Place]) -> str:
        """ "The milk in the refrigerator or the pantry?", or, when the
        names differ, "The coconut oil in the kitchen rack or the mustard
        oil in the kitchen rack?"."""
        choices = " or ".join(phrase for _, phrase in cls._item_choices(matches, places))
        if len({normalise(m.name) for m in matches}) == 1:
            return f"The {display(said).lower()} in {choices}?"
        return sentence(choices) + "?"

    # --- finding and listing -------------------------------------------------

    def find(self, spoken_name: str) -> str:
        places = self.hb.places()
        matches = find_items(spoken_name, self.hb.items())
        if not matches:
            return clean(f"I don't have any {display(spoken_name).lower()} recorded.")
        lines = []
        for item in matches:
            name = item.name.lower()
            where = self._where(item, places)
            unit = self.hb.unit_of(item.id)
            if item.quantity <= 0:
                lines.append(f"There's no {name} left. It was in {where}.")
            elif item.quantity == 1 and not unit:
                lines.append(f"The {name} is in {where}.")
            else:
                lines.append(f"You have {quantity_phrase(name, item.quantity, unit)}, in {where}.")
        return clean(" ".join(lines))

    def list_place(self, spoken_place: str, limit: int) -> Outcome:
        places = self.hb.places()
        matches = match_places(spoken_place, places)
        if not matches:
            return Outcome(
                speech=clean(f"I don't have a place called the {display(spoken_place)}.")
            )
        if len(matches) > 1:
            phrases = [place_phrase(m, places) for m in matches]
            return _ask(
                Question(
                    LIST_WHICH,
                    "list",
                    [],
                    sentence(" or ".join(phrases)) + "?",
                    options=[m.id for m in matches],
                    subject=str(limit),
                )
            )
        return Outcome(speech=self._listing(matches[0], places, limit))

    def _listing(self, place: Place, places: list[Place], limit: int) -> str:
        inside = descendants(place.id, places)
        contents = [i for i in self.hb.items() if i.parent_id in inside]
        where = place_phrase(place, places)
        if not contents:
            return clean(f"There's nothing recorded in {where}.")

        available = sorted((i for i in contents if i.quantity > 0), key=lambda i: i.name.lower())
        run_out = sorted((i for i in contents if i.quantity <= 0), key=lambda i: i.name.lower())

        lines = []
        if available:
            phrases = []
            for item in available[:limit]:
                unit = self.hb.unit_of(item.id)
                name = item.name.lower()
                if item.quantity == 1 and not unit:
                    phrases.append(name)
                else:
                    phrases.append(quantity_phrase(name, item.quantity, unit))
            if len(available) > limit:
                phrases.append(f"{len(available) - limit} more")
            lines.append(f"In {where}: {join(phrases)}.")
        else:
            lines.append(f"There's nothing left in {where}.")
        if run_out:
            lines.append(f"You've run out of {join([i.name.lower() for i in run_out])}.")
        return clean(" ".join(lines))

    # --- undo ------------------------------------------------------------------

    def undo(self, record: list[dict]) -> str:
        if not record:
            return "There's nothing to undo."
        taken_out: list[str] = []
        # By item: one sentence can change an item twice ("finished the milk
        # and bought two new packets"), and only where it ends is said.
        restored: dict[str, str] = {}
        removed_places: list[str] = []
        for op in reversed(record):
            if op["op"] == "qty":
                self.hb.set_quantity(op["id"], op["before"])
                before, unit = op["before"], op.get("unit") or ""
                amount = f"{number(before)} {spoken(unit, before)}".strip()
                restored[op["id"]] = f"{sentence(op['name'])} is back to {amount}."
            elif op["op"] == "item":
                self.hb.delete(op["id"])
                taken_out.append(op["name"])
            elif op["op"] == "place":
                self.hb.delete(op["id"])
                removed_places.append(op["name"])

        lines = ["Undone."]
        if taken_out:
            lines.append(f"I've taken out the {join(list(reversed(taken_out)))}.")
        lines.extend(reversed(list(restored.values())))
        if removed_places:
            lines.append(f"I've removed the place called the {join(removed_places)}.")
        return clean(" ".join(lines))
