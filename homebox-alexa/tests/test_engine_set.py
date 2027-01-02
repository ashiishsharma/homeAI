"""Setting a count: "I have 39 eggs now" makes it 39, whatever it was."""

import pytest

from homebox_alexa.engine import CLASH, HOW_MUCH, WHERE, WHICH_ITEM, Engine, Pending, Question
from homebox_alexa.homebox import HomeboxUnavailable


def item(name, quantity=None, unit="", place="") -> Pending:
    return Pending.from_parsed(
        {
            "name": name,
            "quantity": quantity,
            "unit": unit,
            "place": place,
            "category": "Groceries",
            "all": False,
        }
    )


def roundtrip(question: Question) -> Question:
    return Question.from_dict(question.to_dict())


def test_set_replaces_the_count_and_reads_back(hb):
    # "update the total eggs count in kitchen refrigerator to thirty nine"
    out = Engine(hb).set_count([item("eggs", 39, place="refrigerator")], None)

    assert out.question is None
    assert hb.item_named("eggs").quantity == 39
    assert out.speech == "You now have 39 eggs, in the refrigerator."
    assert out.saved == 1


def test_set_records_the_old_count_for_undo(hb):
    engine = Engine(hb)
    out = engine.set_count([item("eggs", 39)], None)

    assert out.undo == [
        {"op": "qty", "id": hb.item_named("eggs").id, "name": "eggs", "before": 6.0, "unit": ""}
    ]
    engine.undo(out.undo)
    assert hb.item_named("eggs").quantity == 6


def test_set_lower_than_before(hb):
    out = Engine(hb).set_count([item("eggs", 2)], None)

    assert hb.item_named("eggs").quantity == 2
    assert out.speech == "You now have 2 eggs, in the refrigerator."


def test_set_to_zero_reads_as_run_out(hb):
    out = Engine(hb).set_count([item("eggs", 0)], None)

    assert hb.item_named("eggs").quantity == 0
    assert out.speech == "There's no eggs left. It was in the refrigerator."


def test_set_without_a_unit_uses_the_stored_one(hb):
    out = Engine(hb).set_count([item("rice", 2)], None)

    assert hb.item_named("rice").quantity == 2
    assert out.speech == "Rice is now 2 kilos, in the pantry."


def test_set_converts_the_unit_said(hb):
    Engine(hb).set_count([item("rice", 500, "grams")], None)

    assert hb.item_named("rice").quantity == pytest.approx(0.5)


def test_set_with_count_as_the_unit(hb):
    out = Engine(hb).set_count([item("eggs", 39, "count")], None)

    assert out.question is None
    assert hb.item_named("eggs").quantity == 39


def test_set_unit_clash_asks_and_applies_the_factor(hb):
    engine = Engine(hb)
    asked = engine.set_count([item("milk", 1, "litre")], None)

    assert asked.question.type == CLASH
    assert asked.question.kind == "set"
    assert asked.speech == "You have milk in packets. How many packets is a litre?"
    assert hb.writes == []

    out = engine.answer(roundtrip(asked.question), "two", None)

    assert out.question is None
    assert hb.item_named("milk").quantity == 2


def test_set_without_a_number_asks_how_many_now(hb):
    engine = Engine(hb)
    asked = engine.set_count([item("eggs")], None)

    assert asked.question.type == HOW_MUCH
    assert asked.question.kind == "set"
    assert asked.speech == "How many eggs do you have now?"
    assert hb.writes == []

    out = engine.answer(roundtrip(asked.question), "thirty nine", None)

    assert out.question is None
    assert hb.item_named("eggs").quantity == 39
    assert out.speech == "You now have 39 eggs, in the refrigerator."


def test_set_without_a_number_asks_how_much_of_a_measured_item(hb):
    engine = Engine(hb)
    asked = engine.set_count([item("rice")], None)

    assert asked.speech == "How much rice do you have now?"

    engine.answer(roundtrip(asked.question), "500 grams", None)
    assert hb.item_named("rice").quantity == pytest.approx(0.5)


def test_how_many_now_answered_zero_sets_zero(hb):
    engine = Engine(hb)
    asked = engine.set_count([item("eggs")], None)

    engine.answer(roundtrip(asked.question), "zero", None)
    assert hb.item_named("eggs").quantity == 0


def test_how_many_now_answered_all_of_it_asks_again(hb):
    engine = Engine(hb)
    asked = engine.set_count([item("eggs")], None)

    again = engine.answer(roundtrip(asked.question), "all of it", None)

    assert again.question is not None and again.question.type == HOW_MUCH
    assert hb.writes == []


def test_how_many_now_in_a_unit_that_doesnt_convert_asks_in_the_stored_one(hb):
    engine = Engine(hb)
    asked = engine.set_count([item("rice")], None)

    again = engine.answer(roundtrip(asked.question), "two litres", None)

    assert again.speech == "How much rice do you have now, in kilos?"
    assert hb.writes == []


def test_set_narrows_by_the_place_said(hb):
    hb.add_item("Eggs", 3, "pantry")

    Engine(hb).set_count([item("eggs", 39, place="refrigerator")], None)

    assert hb.item_named("eggs", "fridge").quantity == 39
    assert hb.item_named("eggs", "pantry").quantity == 3


def test_set_of_an_item_in_two_places_asks_which(hb):
    hb.add_item("Eggs", 3, "pantry")
    engine = Engine(hb)

    asked = engine.set_count([item("eggs", 39)], None)
    assert asked.question.type == WHICH_ITEM
    assert asked.question.kind == "set"
    assert asked.speech == "The eggs in the refrigerator or the pantry?"

    engine.answer(roundtrip(asked.question), "the pantry", None)
    assert hb.item_named("eggs", "pantry").quantity == 39
    assert hb.item_named("eggs", "fridge").quantity == 6


def test_set_of_an_unrecorded_item_adds_it(hb):
    out = Engine(hb).set_count([item("ghee", 2, place="pantry")], None)

    ghee = hb.item_named("ghee")
    assert ghee is not None and ghee.quantity == 2 and ghee.parent_id == "pantry"
    assert out.saved == 1


def test_set_of_an_unrecorded_item_asks_where_as_an_add(hb):
    engine = Engine(hb)
    asked = engine.set_count([item("ghee", 2)], None)

    assert asked.question.type == WHERE
    assert asked.question.kind == "add"

    engine.answer(roundtrip(asked.question), "the pantry", None)
    assert hb.item_named("ghee").quantity == 2


@pytest.mark.parametrize("quantity", [None, 0])
def test_set_of_an_unrecorded_item_without_a_count_adds_nothing(hb, quantity):
    out = Engine(hb).set_count([item("ghee", quantity)], None)

    assert out.question is None
    assert out.speech == "I don't have any ghee recorded."
    assert hb.writes == []


def test_set_of_recorded_and_unrecorded_items_sets_only_the_recorded(hb):
    out = Engine(hb).set_count([item("eggs", 39), item("ghee", 2)], None)

    assert hb.item_named("eggs").quantity == 39
    assert hb.item_named("ghee") is None
    assert out.speech == (
        "You now have 39 eggs, in the refrigerator. I don't have any ghee recorded."
    )


def test_failed_set_takes_back_what_it_wrote(hb):
    hb.write_budget = 1
    with pytest.raises(HomeboxUnavailable):
        Engine(hb).set_count([item("eggs", 39), item("milk", 5)], None)

    assert hb.item_named("eggs").quantity == 6
    assert hb.item_named("milk").quantity == 2


@pytest.mark.parametrize(
    "answer", ["39 eggs", "I have 39 eggs now", "39 now", "thirty nine left", "39 remaining"]
)
def test_how_many_now_answered_in_other_words(hb, answer):
    # The item's own name, or "now" or "left", is no unit: it once asked
    # "How many eggs do you have now?" again, word for word.
    engine = Engine(hb)
    asked = engine.set_count([item("eggs")], None)

    out = engine.answer(roundtrip(asked.question), answer, None)

    assert out.question is None
    assert hb.item_named("eggs").quantity == 39
