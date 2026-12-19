"""Finding, listing a place, and undoing the last sentence."""

from homebox_alexa.engine import LIST_WHICH, NEW_PLACE, Engine, Pending, Question


def item(name, quantity=None, unit="", place="", category="Groceries") -> Pending:
    return Pending.from_parsed(
        {
            "name": name,
            "quantity": quantity,
            "unit": unit,
            "place": place,
            "category": category,
            "all": False,
        }
    )


def test_find_available(hb):
    assert Engine(hb).find("the eggs") == "You have 6 eggs, in the refrigerator."


def test_find_with_unit(hb):
    assert Engine(hb).find("milk") == "You have 2 packets of milk, in the refrigerator."


def test_find_single_durable(hb):
    assert Engine(hb).find("drill") == "The drill is in the attic."


def test_find_run_out(hb):
    assert Engine(hb).find("paneer") == "There's no paneer left. It was in the refrigerator."


def test_find_unknown(hb):
    assert Engine(hb).find("ghee") == "I don't have any ghee recorded."


def test_find_in_two_places(hb):
    hb.add_item("Milk", 1, "pantry", "packet")

    speech = Engine(hb).find("milk")

    assert "refrigerator" in speech and "pantry" in speech


def test_list_place_with_run_out_items(hb):
    out = Engine(hb).list_place("fridge", 12)

    assert out.question is None
    assert out.speech.startswith("In the refrigerator:")
    assert "2 packets of milk" in out.speech and "6 eggs" in out.speech
    assert out.speech.endswith("You've run out of paneer.")


def test_list_names_a_single_counted_thing_alone(hb):
    hb.add_item("Butter", 1, "fridge")

    speech = Engine(hb).list_place("refrigerator", 12).speech

    assert "In the refrigerator: butter, " in speech
    assert "1 butter" not in speech


def test_list_includes_child_places(hb):
    assert "1 kilo of rice" in Engine(hb).list_place("kitchen", 12).speech


def test_list_is_trimmed(hb):
    hb.add_item("Butter", 1, "fridge")

    speech = Engine(hb).list_place("fridge", 1).speech

    assert "and 2 more" in speech


def test_list_empty_place(hb):
    assert Engine(hb).list_place("kitchen rack", 12).speech == (
        "There's nothing recorded in the kitchen rack."
    )


def test_list_unknown_place(hb):
    assert Engine(hb).list_place("the loft", 12).speech == "I don't have a place called the loft."


def test_list_ambiguous_place_asks(hb):
    hb.add_item("Saree", 3, "guest-almirah")
    engine = Engine(hb)

    asked = engine.list_place("almirah", 12)

    assert asked.question.type == LIST_WHICH
    out = engine.answer(Question.from_dict(asked.question.to_dict()), "guest room", None)
    assert "3 saree" in out.speech


def test_list_and_find_make_no_writes(hb):
    engine = Engine(hb)
    engine.find("milk")
    engine.list_place("fridge", 12)

    assert hb.writes == []


def test_undo_two_item_add(hb):
    engine = Engine(hb)
    out = engine.add(
        [item("apples", 6, place="fridge"), item("bread", 2, "packet", "fridge")], None
    )

    speech = engine.undo(out.undo)

    assert hb.item_named("apples") is None and hb.item_named("bread") is None
    assert speech.startswith("Undone.")
    assert "apples" in speech and "bread" in speech


def test_undo_removal_restores_quantity(hb):
    engine = Engine(hb)
    out = engine.remove([Pending(name="rice", quantity=None, all=True)])

    speech = engine.undo(out.undo)

    assert hb.item_named("rice").quantity == 1
    assert "rice" in speech.lower() and "1 kilo" in speech


def test_undo_top_up_restores_quantity(hb):
    engine = Engine(hb)
    out = engine.add([item("eggs", 6, place="fridge")], None)

    engine.undo(out.undo)

    assert hb.item_named("eggs").quantity == 6


def test_undo_of_one_item_changed_twice_says_where_it_ended(hb):
    # "I finished the milk and bought two new packets": one record, the
    # same item twice. Undo puts it back as it was before the sentence, and
    # says so once.
    engine = Engine(hb)
    used = engine.remove([Pending(name="milk", all=True)])
    added = engine.add([item("milk", 3, "packet", place="fridge")], None)

    speech = engine.undo(used.undo + added.undo)

    assert hb.item_named("milk").quantity == 2
    assert speech == "Undone. Milk is back to 2 packets."


def test_undo_created_place_deletes_it(hb):
    engine = Engine(hb)
    asked = engine.add([item("suitcase", 1, place="loft", category="Household")], None)
    assert asked.question.type == NEW_PLACE
    out = engine.answer(Question.from_dict(asked.question.to_dict()), "yes", None)

    speech = engine.undo(out.undo)

    assert hb.place_named("loft") is None and hb.item_named("suitcase") is None
    assert "loft" in speech


def test_undo_nothing(hb):
    assert Engine(hb).undo([]) == "There's nothing to undo."
