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
