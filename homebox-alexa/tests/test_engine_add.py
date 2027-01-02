"""Adding: duplicates, units, places, questions, read-back and the undo record."""

import pytest

from homebox_alexa.engine import (
    CLASH,
    NEW_PLACE,
    WHERE,
    WHICH_PLACE,
    Engine,
    PartlySaved,
    Pending,
    Question,
)
from homebox_alexa.homebox import HomeboxUnavailable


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


def test_a_camel_case_place_is_found_and_said_as_words(hb):
    hb.add_place("StoreRoom", id_="store")
    hb.add_place("Almirah", "store", id_="store-almirah")
    engine = Engine(hb)

    saved = engine.add([item("ghee", 1, "jar", place="the storeroom")], None)
    asked = engine.add([item("saree", 1, place="almirah", category="Clothes")], None)
    answered = engine.answer(roundtrip(asked.question), "the store room one", None)

    assert saved.speech == "Saved 1 jar of ghee, in the store room."
    assert hb.item_named("ghee", "store")
    assert "the store room almirah" in asked.speech
    assert answered.question is None
    assert hb.item_named("saree", "store-almirah")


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


def test_count_as_the_unit_is_a_plain_number(hb):
    # "the eggs count in the refrigerator is thirty nine": the model gave
    # the unit "count", which once asked "How many is a count?".
    out = Engine(hb).add([item("eggs", 39, "count", "fridge")], None)

    assert out.question is None
    assert hb.item_named("eggs").quantity == 45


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


# --- Homebox failing partway through a write ------------------------------------


def test_failed_commit_takes_back_what_it_wrote(hb):
    """Milk is topped up (write 1), then saving butter fails (write 2): the
    milk goes back, so the sentence saved nothing and can simply be retried."""
    hb.write_budget = 1
    with pytest.raises(HomeboxUnavailable) as caught:
        Engine(hb).add([item("milk", 1, place="fridge"), item("butter", 1, place="fridge")], None)

    assert not isinstance(caught.value, PartlySaved)
    assert hb.item_named("milk").quantity == 2
    assert hb.item_named("butter") is None


def test_failed_take_back_reports_what_is_still_written(hb):
    hb.write_budget, hb.write_failures = 1, 99
    with pytest.raises(PartlySaved) as caught:
        Engine(hb).add([item("bread", 1, place="kitchen rack"), item("butter", 1, place="fridge")], None)

    bread = hb.item_named("bread", "rack")
    assert bread is not None
    assert caught.value.undo == [{"op": "item", "id": bread.id, "name": "bread"}]


def test_yes_to_a_new_place_takes_the_place_back_if_the_rest_fails(hb):
    engine = Engine(hb)
    asked = engine.add([item("suitcase", 1, place="loft")], None).question

    hb.write_budget = 1  # the place is created, the item is not
    with pytest.raises(HomeboxUnavailable):
        engine.answer(roundtrip(asked), "yes", None)
    assert hb.place_named("loft") is None

    out = engine.answer(roundtrip(asked), "yes", None)
    assert [p.name for p in hb.place_list].count("Loft") == 1
    assert "in the loft" in out.speech


def test_yes_to_a_new_place_that_cannot_be_taken_back_is_in_the_undo(hb):
    engine = Engine(hb)
    asked = engine.add([item("suitcase", 1, place="loft")], None).question

    hb.write_budget, hb.write_failures = 1, 99
    with pytest.raises(PartlySaved) as caught:
        engine.answer(roundtrip(asked), "yes", None)
    loft = hb.place_named("loft")
    assert caught.value.undo == [{"op": "place", "id": loft.id, "name": "loft"}]


# --- answers wrapped in filler words, and repeats -------------------------------


@pytest.mark.parametrize("answer", ["I put it in the loft", "in the loft"])
def test_unknown_place_named_with_filler_is_asked_and_created_by_its_name(hb, answer):
    engine = Engine(hb)
    out = engine.add([item("suitcase", 1)], None)
    out = engine.answer(roundtrip(out.question), answer, None)
    assert out.speech == "I don't have a place called the loft. Should I add it?"

    engine.answer(roundtrip(out.question), "yes", None)
    assert [p.name for p in hb.place_list][-1] == "Loft"


def test_answer_places_puts_each_item_in_its_own_place(hb):
    engine = Engine(hb)
    q = engine.add([item("milk", 1, "packet"), item("eggs", 6)], None).question
    assert q.type == WHERE

    out = engine.answer_places(q, [("milk", "fridge"), ("eggs", "pantry")], None)

    assert out.question is None
    assert hb.item_named("milk", "fridge").quantity == 3
    assert hb.item_named("eggs", "pantry").quantity == 6
    assert hb.item_named("eggs", "fridge").quantity == 6
    assert "Saved" in out.speech


def test_answer_places_asks_again_for_an_item_left_out(hb):
    engine = Engine(hb)
    q = engine.add([item("butter", 1), item("jam", 1, "jar")], None).question

    out = engine.answer_places(q, [("butter", "fridge")], None)

    assert out.question.type == WHERE
    assert out.question.prompt == "Where are you keeping the jam?"
    assert hb.writes == []


def test_answer_places_with_no_matching_item_asks_the_same_question(hb):
    engine = Engine(hb)
    q = engine.add([item("butter", 1)], None).question

    out = engine.answer_places(q, [("ghee", "fridge")], None)

    assert out.question.prompt == q.prompt
    assert hb.writes == []


def test_same_new_item_twice_in_one_sentence_is_saved_once(hb):
    out = Engine(hb).add([item("bread", 1, place="kitchen rack"), item("bread", 2, place="kitchen rack")], None)

    assert len(hb.items_named("bread")) == 1
    assert hb.item_named("bread").quantity == 3
    assert out.speech == "Saved 3 bread, in the kitchen rack."
