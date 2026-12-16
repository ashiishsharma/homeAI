"""Adding: duplicates, units, places, questions, read-back and the undo record."""

from homebox_alexa.engine import (
    CLASH,
    NEW_PLACE,
    WHERE,
    WHICH_PLACE,
    Engine,
    Pending,
    Question,
)


def item(name, quantity=None, unit="", place="", category="Groceries", all_=False) -> Pending:
    return Pending.from_parsed(
        {
            "name": name,
            "quantity": quantity,
            "unit": unit,
            "place": place,
            "category": category,
            "all": all_,
        }
    )


def roundtrip(question: Question) -> Question:
    """Questions live in session attributes between turns."""
    return Question.from_dict(question.to_dict())


def test_two_new_items_in_one_place_are_saved_and_read_back(hb):
    out = Engine(hb).add([item("apples", 6, place="fridge"), item("bread", 2, "packet", "fridge")], None)

    assert out.question is None
    assert out.speech == "Saved 6 apples and 2 packets of bread, in the refrigerator."
    assert out.saved == 2
    assert [op["op"] for op in out.undo] == ["item", "item"]
    apples, bread = hb.item_named("apples", "fridge"), hb.item_named("bread", "fridge")
    assert (apples.quantity, bread.quantity) == (6, 2)
    assert hb.units[bread.id] == "packet" and apples.id not in hb.units
    assert hb.categories[apples.id] == "Groceries"
    assert out.last_place_id == "fridge"


def test_duplicate_raises_quantity(hb):
    out = Engine(hb).add([item("egg", 6, place="the fridge")], None)

    assert len(hb.items_named("eggs")) == 1
    assert hb.item_named("eggs").quantity == 12
    assert "12 eggs" in out.speech and "in the refrigerator" in out.speech
    assert [op["op"] for op in out.undo] == ["qty"]
    assert out.undo[0]["before"] == 6


def test_same_item_in_another_place_is_separate(hb):
    Engine(hb).add([item("milk", 1, "packet", "pantry")], None)

    assert hb.item_named("milk", "pantry").quantity == 1
    assert hb.item_named("milk", "fridge").quantity == 2


def test_missing_place_asks_where(hb):
    out = Engine(hb).add([item("milk", 2, "packet"), item("eggs", 6)], None)

    assert out.question.type == WHERE
    assert out.speech == "Where are you keeping the milk and eggs?"
    assert hb.writes == []


def test_where_answer_saves_all(hb):
    engine = Engine(hb)
    asked = engine.add([item("butter", 1), item("cheese", 2, "packet")], None)

    out = engine.answer(roundtrip(asked.question), "the fridge", None)

    assert out.question is None
    assert out.saved == 2
    assert hb.item_named("butter", "fridge") and hb.item_named("cheese", "fridge")


def test_same_place_reuses_last_place(hb):
    engine = Engine(hb)
    asked = engine.add([item("ghee", 1)], None)

    out = engine.answer(roundtrip(asked.question), "same place", "pantry")

    assert out.question is None
    assert hb.item_named("ghee", "pantry")


def test_same_place_without_a_last_place_asks_again(hb):
    engine = Engine(hb)
    asked = engine.add([item("ghee", 1)], None)

    out = engine.answer(roundtrip(asked.question), "same place", None)

    assert out.question.type == WHERE
    assert hb.writes == []


def test_ambiguous_place_asks_which(hb):
    out = Engine(hb).add([item("shirt", 2, place="almirah", category="Clothes")], None)

    assert out.question.type == WHICH_PLACE
    assert out.speech == "The bedroom almirah or the guest room almirah?"
    assert sorted(out.question.options) == ["bed-almirah", "guest-almirah"]
    assert hb.writes == []


def test_which_answer_resolves(hb):
    engine = Engine(hb)
    asked = engine.add([item("shirt", 2, place="almirah", category="Clothes")], None)

    out = engine.answer(roundtrip(asked.question), "bedroom", None)

    assert out.question is None
    assert hb.item_named("shirt", "bed-almirah").quantity == 2


def test_which_answer_by_ordinal(hb):
    engine = Engine(hb)
    asked = engine.add([item("shirt", 2, place="almirah", category="Clothes")], None)
    second = asked.question.options[1]

    engine.answer(roundtrip(asked.question), "the second one", None)

    assert hb.item_named("shirt", second)


def test_unclear_which_answer_asks_again(hb):
    engine = Engine(hb)
    asked = engine.add([item("shirt", 2, place="almirah")], None)

    out = engine.answer(roundtrip(asked.question), "the kitchen", None)

    assert out.question.type == WHICH_PLACE
    assert hb.writes == []


def test_unknown_place_asks_before_creating(hb):
    out = Engine(hb).add([item("suitcase", 1, place="the loft", category="Household")], None)

    assert out.question.type == NEW_PLACE
    assert out.speech == "I don't have a place called the loft. Should I add it?"
    assert hb.writes == []


def test_yes_creates_place_and_saves(hb):
    engine = Engine(hb)
    asked = engine.add([item("suitcase", 1, place="loft", category="Household")], None)

    out = engine.answer(roundtrip(asked.question), "yes", None)

    loft = hb.place_named("loft")
    assert loft is not None and loft.name == "Loft" and loft.parent_id is None
    assert hb.item_named("suitcase", loft.id)
    assert [op["op"] for op in out.undo] == ["place", "item"]


def test_no_asks_where_again(hb):
    engine = Engine(hb)
    asked = engine.add([item("suitcase", 1, place="loft")], None)

    out = engine.answer(roundtrip(asked.question), "no", None)

    assert out.question.type == WHERE
    assert out.speech == "Where should the suitcase go, then?"
    assert hb.place_named("loft") is None


def test_add_without_unit_assumes_stored_unit_and_reads_back(hb):
    out = Engine(hb).add([item("rice", 1, place="pantry")], None)

    assert hb.item_named("rice").quantity == 2
    assert "Rice is now 2 kilos" in out.speech


def test_add_converts_grams_to_stored_kilos(hb):
    engine = Engine(hb)
    engine.add([item("rice", 300, "grams", "pantry")], None)
    out = engine.add([item("rice", 200, "g", "pantry")], None)

    assert hb.item_named("rice").quantity == 1.5
    assert "1.5 kilos" in out.speech


def test_float_noise_never_reaches_speech(hb):
    rice = hb.item_named("rice")
    hb.item_map[rice.id].quantity = 0.2

    out = Engine(hb).add([item("rice", 300, "g", "pantry")], None)

    assert "0.5 kilos" in out.speech


def test_unit_clash_asks_and_applies_factor(hb):
    engine = Engine(hb)
    asked = engine.add([item("milk", 1, "litre", "fridge")], None)

    assert asked.question.type == CLASH
    assert "You have milk in packets. How many packets is a litre?" == asked.speech
    assert hb.writes == []

    out = engine.answer(roundtrip(asked.question), "two", None)

    assert out.question is None
    assert hb.item_named("milk", "fridge").quantity == 4


def test_durable_item_follows_the_same_rules(hb):
    engine = Engine(hb)
    engine.add([item("drill", 1, place="attic", category="Tools")], None)
    engine.add([item("jacket", 1, place="bedroom almirah", category="Clothes")], None)

    assert hb.item_named("drill").quantity == 2
    jacket = hb.item_named("jacket", "bed-almirah")
    assert jacket is not None and hb.categories[jacket.id] == "Clothes"


def test_no_quantity_defaults_to_one(hb):
    Engine(hb).add([item("lamp", None, place="attic", category="Household")], None)

    assert hb.item_named("lamp", "attic").quantity == 1


def test_questions_survive_session_attributes(hb):
    asked = Engine(hb).add([item("milk", 2, "packet"), item("eggs", 6)], None)

    again = roundtrip(asked.question)

    assert again == asked.question
