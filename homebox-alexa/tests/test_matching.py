import pytest

from homebox_alexa.engine import choose
from homebox_alexa.matching import (
    descendants,
    find_items,
    match_places,
    normalise,
    place_names_for_model,
    place_phrase,
    place_words,
    same_name,
    sentence_place,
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


def _named(store_name: str) -> list[Place]:
    """A household named the way people name places in Homebox's web UI:
    camel case or not, and a longer name holding a shorter one."""
    return [
        Place("kitchen", "Kitchen", None),
        Place("open", "OpenAlmirah", "kitchen"),
        Place("kit-attic", "Attic", "kitchen"),
        Place("store", store_name, None),
        Place("store-almirah", "Almirah", "store"),
        Place("store-attic", "Attic", "store"),
        Place("bedroom", "Bedroom", None),
        Place("bed-almirah", "Almirah", "bedroom"),
        Place("bath", "Bathroom", None),
    ]


@pytest.mark.parametrize("store_name", ["StoreRoom", "Store Room", "Storeroom", "store room"])
@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("store room", ["store"]),
        ("the storeroom", ["store"]),
        ("StoreRoom", ["store"]),
        ("in the store rooms", ["store"]),
        ("store room almirah", ["store-almirah"]),
        ("the storeroom almirah", ["store-almirah"]),
        ("StoreRoom Almirah", ["store-almirah"]),
        ("the almirah in the store room", ["store-almirah"]),
        ("store room attic", ["store-attic"]),
        ("open almirah", ["open"]),
        ("OpenAlmirah", ["open"]),
        ("the almirah", ["bed-almirah", "store-almirah"]),
        ("bath room", ["bath"]),
        ("bathroom", ["bath"]),
        ("attic", ["kit-attic", "store-attic"]),
    ],
)
def test_a_place_matches_however_its_name_is_written(store_name, spoken, expected):
    assert _ids(match_places(spoken, _named(store_name))) == expected


def test_a_shorter_name_said_apart_from_a_longer_one_still_counts():
    places = _named("StoreRoom")

    assert _ids(match_places("the almirah, not the open almirah", places)) == [
        "bed-almirah",
        "open",
        "store-almirah",
    ]


@pytest.mark.parametrize("store_name", ["StoreRoom", "Store Room", "store room"])
def test_a_place_is_said_as_words_however_its_name_is_written(store_name):
    places = _named(store_name)
    by_id = {p.id: p for p in places}

    assert place_phrase(by_id["store"], places) == "the store room"
    assert place_phrase(by_id["store-almirah"], places) == "the store room almirah"
    assert place_phrase(by_id["store-attic"], places) == "the store room attic"
    assert place_phrase(by_id["open"], places) == "the open almirah"


def test_the_model_is_told_each_name_and_each_shared_one_with_its_parents():
    assert place_names_for_model(_named("StoreRoom")) == [
        "Almirah",
        "Attic",
        "Bathroom",
        "Bedroom",
        "Bedroom Almirah",
        "Kitchen",
        "Kitchen Attic",
        "Open Almirah",
        "Store Room",
        "Store Room Almirah",
        "Store Room Attic",
    ]


@pytest.mark.parametrize("offered_store", ["the store room attic", "the storeroom attic"])
@pytest.mark.parametrize("said", ["the store room one", "the storeroom one", "store room"])
def test_a_which_one_answer_matches_however_it_is_written(offered_store, said):
    options = [("bed", "the bedroom attic"), ("kit", "the kitchen attic"), ("store", offered_store)]

    assert choose(said, options) == "store"


@pytest.mark.parametrize(
    "sentence, leave_out, expected",
    [
        ("I put the shawl in the almirah in the store room", ["shawl"], "store room almirah"),
        ("I kept the mixer in the kitchen attic", ["mixer"], "kitchen attic"),
        ("I kept the rice sacks in the storeroom", ["rice sacks"], "store room"),
        ("I kept the kitchen mixer in the bathroom", ["kitchen mixer"], "bathroom"),
        # One name shared by several places: the which-one question asks.
        ("I put the suitcase in the almirah", ["suitcase"], "almirah"),
        ("I bought a new kitchen", ["kitchen"], ""),
        ("the shawl is in the bathroom or the bedroom", ["shawl"], ""),
        ("I kept the jam, and what's in the bathroom", ["jam", "the bathroom"], ""),
        ("I bought jam", ["jam"], ""),
    ],
)
def test_the_place_a_sentence_names_apart_from_what_it_leaves_out(sentence, leave_out, expected):
    assert sentence_place(sentence, leave_out, _named("StoreRoom")) == expected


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
