import pytest

from homebox_alexa.matching import (
    descendants,
    find_items,
    match_places,
    normalise,
    place_phrase,
    place_words,
    same_name,
)
from homebox_alexa.records import Item, Place

PLACES = [
    Place("kitchen", "Kitchen", None),
    Place("fridge", "Refrigerator", "kitchen"),
    Place("pantry", "Pantry", "kitchen"),
    Place("rack", "Kitchen rack", "kitchen"),
    Place("bedroom", "Bedroom", None),
    Place("bed-almirah", "Almirah", "bedroom"),
    Place("guest", "Guest room", None),
    Place("guest-almirah", "Almirah", "guest"),
    Place("attic", "Attic", None),
]


def _ids(places):
    return sorted(p.id for p in places)


def test_normalise_drops_articles_and_case():
    assert normalise("The Eggs!") == "egg"


def test_normalise_and_same_name():
    assert same_name("the eggs", "Egg")
    assert same_name("Tomatoes", "tomato")
    assert same_name("glass", "Glass")
    assert same_name("boxes", "box")
    assert same_name("berries", "berry")
    assert not same_name("milk", "rice")


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("fridge", ["fridge"]),
        ("the fridge", ["fridge"]),
        ("Refrigerator", ["fridge"]),
        ("almirah", ["bed-almirah", "guest-almirah"]),
        ("bedroom almirah", ["bed-almirah"]),
        ("kitchen", ["kitchen"]),
        ("kitchen rack", ["rack"]),
        ("the attic", ["attic"]),
        ("loft", []),
        ("", []),
    ],
)
def test_match_places(spoken, expected):
    assert _ids(match_places(spoken, PLACES)) == expected


def test_place_answer_with_filler_words():
    assert _ids(match_places("I put them in the fridge", PLACES)) == ["fridge"]
    assert _ids(match_places("in the guest room almirah please", PLACES)) == ["guest-almirah"]


def test_place_phrase():
    by_id = {p.id: p for p in PLACES}

    assert place_phrase(by_id["fridge"], PLACES) == "the refrigerator"
    assert place_phrase(by_id["bed-almirah"], PLACES) == "the bedroom almirah"
    assert place_phrase(by_id["attic"], PLACES) == "the attic"


def test_descendants():
    assert descendants("kitchen", PLACES) == {"kitchen", "fridge", "pantry", "rack"}
    assert descendants("attic", PLACES) == {"attic"}


def test_find_items():
    items = [
        Item("1", "Egg", 6, "fridge"),
        Item("2", "Milk", 2, "fridge"),
        Item("3", "Milk", 1, "pantry"),
        Item("4", "Rice", 1, "pantry"),
    ]

    assert [i.id for i in find_items("the eggs", items)] == ["1"]
    assert sorted(i.id for i in find_items("milk", items)) == ["2", "3"]
    assert find_items("ghee", items) == []


def test_find_items_falls_back_to_whole_words():
    items = [Item("1", "Toned milk", 1, "fridge"), Item("2", "Rice", 1, "pantry")]

    assert [i.id for i in find_items("milk", items)] == ["1"]
    assert find_items("mil", items) == []


def test_place_phrase_walks_up_until_unique():
    places = PLACES + [
        Place("bed-shelf", "Top shelf", "bed-almirah"),
        Place("guest-shelf", "Top shelf", "guest-almirah"),
    ]
    by_id = {p.id: p for p in places}

    assert place_phrase(by_id["bed-shelf"], places) == "the bedroom almirah top shelf"
    assert place_phrase(by_id["guest-shelf"], places) == "the guest room almirah top shelf"
    assert place_phrase(by_id["bed-almirah"], places) == "the bedroom almirah"


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("I put it in the loft", "the loft"),
        ("in the loft", "the loft"),
        ("we kept them inside the store room", "the store room"),
        ("the loft", "the loft"),
        ("loft", "loft"),
    ],
)
def test_place_words(spoken, expected):
    assert place_words(spoken) == expected
