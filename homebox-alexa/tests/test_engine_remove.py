"""Using up: the same rules for groceries and for durable things."""

import pytest

from homebox_alexa.engine import CLASH, HOW_MUCH, WHICH_ITEM, Engine, Pending, Question
from homebox_alexa.homebox import HomeboxUnavailable


def item(name, quantity=None, unit="", place="", all_=False) -> Pending:
    return Pending.from_parsed(
        {
            "name": name,
            "quantity": quantity,
            "unit": unit,
            "place": place,
            "category": "Other",
            "all": all_,
        }
    )


def roundtrip(question: Question) -> Question:
    return Question.from_dict(question.to_dict())


def test_finish_sets_zero_and_keeps_place(hb):
    out = Engine(hb).remove([item("milk", all_=True)])

    milk = hb.item_named("milk")
    assert milk is not None and milk.quantity == 0 and milk.parent_id == "fridge"
    assert out.speech == "There's no milk left. It was in the refrigerator."
    assert out.saved == 1


def test_a_number_said_beats_all_gone(hb):
    # "used up one twenty eight eggs", out of 167: the model set "all" as
    # well as the number, and every egg was taken.
    hb.item_map[hb.item_named("eggs").id].quantity = 167

    out = Engine(hb).remove([item("eggs", 128, all_=True)])

    assert hb.item_named("eggs").quantity == 39
    assert out.speech == "You have 39 eggs left, in the refrigerator."


def test_all_gone_with_the_whole_amount_said_empties_it(hb):
    out = Engine(hb).remove([item("eggs", 6, all_=True)])

    assert hb.item_named("eggs").quantity == 0
    assert out.speech == "There's no eggs left. It was in the refrigerator."


def test_all_gone_with_a_number_said_converts_units(hb):
    Engine(hb).remove([item("rice", 300, "g", all_=True)])

    assert hb.item_named("rice").quantity == pytest.approx(0.7)


def test_stated_amount_subtracts(hb):
    out = Engine(hb).remove([item("eggs", 2)])

    assert hb.item_named("eggs").quantity == 4
    assert out.speech == "You have 4 eggs left, in the refrigerator."


def test_using_more_than_recorded_sets_zero_and_says_so(hb):
    out = Engine(hb).remove([item("eggs", 10)])

    assert hb.item_named("eggs").quantity == 0
    assert "only had 6" in out.speech
    assert "refrigerator" in out.speech


def test_no_amount_counted_item_loses_one(hb):
    Engine(hb).remove([item("eggs")])

    assert hb.item_named("eggs").quantity == 5


def test_no_amount_measured_item_asks_how_much(hb):
    engine = Engine(hb)
    asked = engine.remove([item("rice")])

    assert asked.question.type == HOW_MUCH
    assert asked.speech == "How much rice did you use?"
    assert hb.writes == []

    engine.answer(roundtrip(asked.question), "half a kilo", None)

    assert hb.item_named("rice").quantity == 0.5


def test_how_much_all_of_it(hb):
    engine = Engine(hb)
    asked = engine.remove([item("rice")])

    engine.answer(roundtrip(asked.question), "all of it", None)

    assert hb.item_named("rice").quantity == 0


def test_how_much_answer_in_words(hb):
    engine = Engine(hb)
    asked = engine.remove([item("rice")])

    engine.answer(roundtrip(asked.question), "two hundred grams", None)

    assert hb.item_named("rice").quantity == 0.8


def test_how_much_in_an_unconvertible_unit_asks_again(hb):
    engine = Engine(hb)
    asked = engine.remove([item("rice")])

    out = engine.answer(roundtrip(asked.question), "two cups", None)

    assert out.question.type == HOW_MUCH
    assert hb.writes == []


def test_stated_amount_converts_units(hb):
    Engine(hb).remove([item("rice", 250, "grams")])

    assert hb.item_named("rice").quantity == 0.75


def test_removal_unit_clash_asks(hb):
    engine = Engine(hb)
    asked = engine.remove([item("milk", 1, "litre")])

    assert asked.question.type == CLASH
    engine.answer(roundtrip(asked.question), "2", None)

    assert hb.item_named("milk").quantity == 0


def test_unknown_item_is_not_found(hb):
    out = Engine(hb).remove([item("ghee", all_=True)])

    assert out.speech == "I don't have any ghee recorded."
    assert hb.writes == []
    assert out.saved == 0


def test_found_and_unknown_items_in_one_sentence(hb):
    out = Engine(hb).remove([item("ghee", all_=True), item("milk", all_=True)])

    assert "I don't have any ghee recorded." in out.speech
    assert "There's no milk left." in out.speech
    assert hb.item_named("milk").quantity == 0


def test_item_in_two_places_asks_which(hb):
    hb.add_item("Milk", 1, "pantry", "packet")
    engine = Engine(hb)

    asked = engine.remove([item("milk", all_=True)])

    assert asked.question.type == WHICH_ITEM
    assert "refrigerator" in asked.speech and "pantry" in asked.speech
    assert hb.writes == []

    engine.answer(roundtrip(asked.question), "the pantry", None)

    assert hb.item_named("milk", "pantry").quantity == 0
    assert hb.item_named("milk", "fridge").quantity == 2


def test_place_said_narrows_the_item(hb):
    hb.add_item("Milk", 1, "pantry", "packet")

    out = Engine(hb).remove([item("milk", all_=True, place="pantry")])

    assert out.question is None
    assert hb.item_named("milk", "pantry").quantity == 0


def test_durable_item_removed_with_the_same_rules(hb):
    out = Engine(hb).remove([item("drill", all_=True)])

    assert out.speech == "There's no drill left. It was in the attic."
    assert hb.item_named("drill").quantity == 0


def test_remove_records_undo_ops(hb):
    out = Engine(hb).remove([item("eggs", 2)])

    assert out.undo == [
        {"op": "qty", "id": hb.item_named("eggs").id, "name": "eggs", "before": 6.0, "unit": ""}
    ]


def test_which_item_names_the_items_when_their_names_differ(hb):
    hb.add_item("Coconut oil", 1, "rack", "l")
    hb.add_item("Mustard oil", 1, "rack", "l")
    engine = Engine(hb)

    out = engine.remove([item("oil", all_=True)])
    assert out.speech == "The coconut oil in the kitchen rack or the mustard oil in the kitchen rack?"

    engine.answer(roundtrip(out.question), "the mustard one", None)
    assert hb.item_named("mustard oil").quantity == 0
    assert hb.item_named("coconut oil").quantity == 1


def test_failed_removal_takes_back_what_it_wrote(hb):
    hb.write_budget = 1
    with pytest.raises(HomeboxUnavailable):
        Engine(hb).remove([item("eggs", 2), item("milk", all_=True)])

    assert hb.item_named("eggs").quantity == 6
    assert hb.item_named("milk").quantity == 2
