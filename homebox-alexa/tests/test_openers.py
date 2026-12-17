"""Free text is sorted by its opening words, the same carriers the
interaction model uses, so a sentence works whichever intent Alexa matched."""

import pytest

from homebox_alexa.openers import (
    ADD,
    CONTINUE,
    DONE,
    FIND,
    HELP,
    LIST,
    NO,
    NONE,
    REMOVE,
    REMOVE_ALL,
    STOP,
    UNDO,
    YES,
    classify,
)


@pytest.mark.parametrize(
    ("text", "kind", "payload"),
    [
        ("I bought two eggs", ADD, "I bought two eggs"),
        ("add milk", ADD, "add milk"),
        ("I'm putting rice in the pantry", ADD, "I'm putting rice in the pantry"),
        ("I put them in the fridge", ADD, "I put them in the fridge"),
        ("I finished the milk", REMOVE_ALL, "I finished the milk"),
        ("the milk is finished", REMOVE_ALL, "the milk is finished"),
        ("we're out of ghee", REMOVE_ALL, "we're out of ghee"),
        ("I gave away the drill", REMOVE_ALL, "I gave away the drill"),
        ("I threw away the bread", REMOVE_ALL, "I threw away the bread"),
        ("I used up the rice", REMOVE_ALL, "I used up the rice"),
        ("remove the old shoes", REMOVE_ALL, "remove the old shoes"),
        ("I used two eggs", REMOVE, "I used two eggs"),
        ("I took out the drill", REMOVE, "I took out the drill"),
        ("what all items are available in the refrigerator", LIST, "the refrigerator"),
        ("What's in the fridge?", LIST, "the fridge"),
        ("what do we have in the attic", LIST, "the attic"),
        ("what all I have in my kitchen", LIST, "my kitchen"),
        ("what all do I have in the fridge", LIST, "the fridge"),
        ("what all we have in the attic", LIST, "the attic"),
        ("what all items do we have in the almirah", LIST, "the almirah"),
        ("what I have in the pantry", LIST, "the pantry"),
        ("what have I got in the kitchen rack", LIST, "the kitchen rack"),
        ("where is the drill", FIND, "the drill"),
        ("how much rice is left", FIND, "rice"),
        ("do we have ghee", FIND, "ghee"),
        ("undo that", UNDO, ""),
        ("that's wrong", UNDO, ""),
        ("continue", CONTINUE, ""),
        ("go on", CONTINUE, ""),
        ("that's all", DONE, ""),
        ("nothing", DONE, ""),
        ("done", DONE, ""),
        ("stop", STOP, ""),
        ("cancel", STOP, ""),
        ("yes", YES, ""),
        ("no", NO, ""),
        ("help", HELP, ""),
        ("milk", NONE, ""),
        ("two packets of milk in the fridge", NONE, ""),
    ],
)
def test_classify_table(text, kind, payload):
    assert classify(text) == (kind, payload)


def test_whole_words_only():
    """ "address book" must not be read as "add ..."."""
    assert classify("address book")[0] == NONE


@pytest.mark.parametrize(
    ("text", "kind", "payload"),
    [
        # "I have / I've / we have" forms, and "placed" and "added".
        ("I have kept two packets of milk in the fridge", ADD, None),
        ("I've put the drill in the attic", ADD, None),
        ("we have bought rice", ADD, None),
        ("I placed the suitcase in the loft", ADD, None),
        ("I've added eggs", ADD, None),
        ("I've taken out the drill", REMOVE, None),
        ("I have thrown away the bread", REMOVE_ALL, None),
        ("I've given away the drill", REMOVE_ALL, None),
        # The spec's one-shot: "ask home box where the ghee is".
        ("where the ghee is", FIND, "the ghee"),
        ("where the keys are", FIND, "the keys"),
        ("where the drill is kept", FIND, "the drill"),
    ],
)
def test_more_ways_to_say_it(text, kind, payload):
    assert classify(text) == (kind, text if payload is None else payload)
