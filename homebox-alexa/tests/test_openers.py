"""Only a few exact control words are handled without the model.

Everything else, however it's worded, goes to the model, so these must match
the whole utterance and nothing more.
"""

import pytest

from homebox_alexa.openers import CONTINUE, DONE, HELP, NO, STOP, UNDO, YES, control


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("stop", STOP),
        ("cancel", STOP),
        ("exit", STOP),
        ("bye", STOP),
        ("Never mind", STOP),
        ("continue", CONTINUE),
        ("go on", CONTINUE),
        ("carry on", CONTINUE),
        ("undo", UNDO),
        ("undo that", UNDO),
        ("that's wrong", UNDO),
        ("that's all", DONE),
        ("done", DONE),
        ("nothing else", DONE),
        ("help", HELP),
        ("yes", YES),
        ("yeah", YES),
        ("no", NO),
        ("nope", NO),
        ("Stop.", STOP),
        ("That’s all!", DONE),
    ],
)
def test_control_words(text, kind):
    assert control(text) == kind


@pytest.mark.parametrize(
    "text",
    [
        "what all I have in my kitchen",
        "I bought milk",
        "the fridge",
        "stop the milk",
        "undo the rice",
        "yes in the fridge",
        "no not the fridge",
        "no, put it in the attic",
        "nah, leave it",
        "help me find the drill",
        "",
        "   ",
    ],
)
def test_everything_else_is_for_the_model(text):
    assert control(text) is None
