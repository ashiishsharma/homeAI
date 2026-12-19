"""Renaming a stored item: only its name changes."""

from homebox_alexa.engine import WHICH_ITEM, Engine, Pending, Question


def chilli(place: str = "", new: str = "green chilli") -> Pending:
    p = Pending.from_parsed({"name": "chilli", "place": place})
    p.new_name = new
    return p


def test_rename_changes_only_the_name(hb):
    cid = hb.add_item("Chilli", 100, "fridge", "g")

    out = Engine(hb).rename(chilli())

    assert out.speech == "Renamed the chilli in the refrigerator to green chilli."
    item = hb.item_map[cid]
    assert (item.name, item.quantity, item.parent_id) == ("Green chilli", 100, "fridge")
    assert hb.units[cid] == "g"
    assert hb.writes == [("rename_item", cid, "Green chilli")]
    assert out.undo == [{"op": "rename", "id": cid, "name": "green chilli", "before": "Chilli"}]
    assert out.saved == 0


def test_rename_drops_a_leading_article_from_the_new_name(hb):
    cid = hb.add_item("Chilli", 1, "fridge")

    Engine(hb).rename(chilli(new="the green chilli"))

    assert hb.item_map[cid].name == "Green chilli"


def test_rename_a_place_said_narrows_the_match(hb):
    fridge = hb.add_item("Chilli", 1, "fridge")
    rack = hb.add_item("Chilli", 1, "rack")

    Engine(hb).rename(chilli(place="fridge"))

    assert hb.item_map[fridge].name == "Green chilli"
    assert hb.item_map[rack].name == "Chilli"


def test_rename_in_two_places_asks_which_then_renames_the_one_chosen(hb):
    fridge = hb.add_item("Chilli", 1, "fridge")
    rack = hb.add_item("Chilli", 1, "rack")
    engine = Engine(hb)

    asked = engine.rename(chilli())

    assert (asked.question.type, asked.question.kind) == (WHICH_ITEM, "rename")
    assert asked.speech == "The chilli in the refrigerator or the kitchen rack?"
    assert hb.writes == []

    question = Question.from_dict(asked.question.to_dict())
    out = engine.answer(question, "the kitchen rack", None)

    assert out.speech == "Renamed the chilli in the kitchen rack to green chilli."
    assert hb.item_map[rack].name == "Green chilli"
    assert hb.item_map[fridge].name == "Chilli"


def test_rename_unknown_item_says_so(hb):
    out = Engine(hb).rename(chilli())

    assert out.speech == "I don't have any chilli recorded."
    assert hb.writes == []


def test_rename_a_run_out_item(hb):
    Engine(hb).rename(Pending(name="paneer", new_name="malai paneer"))

    assert hb.item_named("malai paneer", "fridge").quantity == 0


def test_rename_onto_a_name_used_in_the_same_place_changes_nothing(hb):
    hb.add_item("Chilli", 1, "fridge")
    hb.add_item("Green chilli", 2, "fridge")

    out = Engine(hb).rename(chilli())

    assert out.speech == (
        "You already have green chilli in the refrigerator, so I've left the chilli as it is."
    )
    assert hb.writes == []
    assert out.undo == []


def test_rename_onto_a_name_used_in_another_place_is_fine(hb):
    cid = hb.add_item("Chilli", 1, "fridge")
    hb.add_item("Green chilli", 2, "rack")

    Engine(hb).rename(chilli())

    assert hb.item_map[cid].name == "Green chilli"


def test_rename_to_the_same_name_changes_nothing(hb):
    hb.add_item("Chilli", 1, "fridge")

    out = Engine(hb).rename(chilli(new="chilli"))

    assert out.speech == "It's already called chilli."
    assert hb.writes == []


def test_undo_a_rename_puts_the_old_name_back(hb):
    cid = hb.add_item("Chilli", 1, "fridge")
    engine = Engine(hb)
    out = engine.rename(chilli())

    assert engine.undo(out.undo) == "Undone. The green chilli is called chilli again."
    assert hb.item_map[cid].name == "Chilli"


def test_taking_back_a_rename_never_deletes_the_item(hb):
    cid = hb.add_item("Green chilli", 1, "fridge")
    op = {"op": "rename", "id": cid, "name": "green chilli", "before": "Chilli"}

    Engine(hb)._rollback([op])

    assert hb.item_map[cid].name == "Chilli"


def test_undo_puts_back_a_name_typed_in_lower_case_exactly(hb):
    cid = hb.add_item("iPad charger", 1, "rack")
    engine = Engine(hb)
    out = engine.rename(Pending(name="ipad charger", new_name="white charger"))

    assert hb.item_map[cid].name == "White charger"
    engine.undo(out.undo)
    assert hb.item_map[cid].name == "iPad charger"
