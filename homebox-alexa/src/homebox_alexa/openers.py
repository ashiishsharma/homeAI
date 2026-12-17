"""Sorting a free-text sentence by its opening words.

Most turns elicit AnswerIntent's free-text slot, so Alexa hands over the
whole sentence, opening words included. These lists are the same carrier
phrases the interaction model gives each intent
(``test_interaction_model.py`` pins that), so a sentence means the same
thing whether Alexa matched an intent or passed it through as an answer.
"""

import re

from .engine import is_no, is_yes

ADD = "add"
REMOVE = "remove"
REMOVE_ALL = "remove_all"
LIST = "list"
FIND = "find"
UNDO = "undo"
CONTINUE = "continue"
YES = "yes"
NO = "no"
DONE = "done"
STOP = "stop"
HELP = "help"
NONE = "none"

ADD_OPENERS = (
    "i bought", "we bought", "i've bought", "i have bought", "add", "please add",
    "i'm adding", "i am adding", "i'm putting", "i am putting", "i put", "we put",
    "i kept", "we kept", "i've kept", "i'm keeping", "i am keeping", "i'm storing",
    "i am storing", "i stored", "store", "i got", "we got", "i've got", "put away",
    "i put away", "we have bought", "we've bought", "i have kept", "we have kept",
    "we've kept", "i have put", "i've put", "we have put", "we've put", "i have stored",
    "i've stored", "we stored", "we've stored", "i placed", "we placed", "i've placed",
    "i have placed", "i added", "we added", "i've added", "i have added",
)  # fmt: skip
REMOVE_OPENERS = (
    "i used", "we used", "i've used", "i have used", "i took out", "we took out",
    "i took", "take out", "we've used", "we have used", "i've taken out",
    "i have taken out", "we've taken out", "we have taken out",
)  # fmt: skip
REMOVE_ALL_OPENERS = (
    "i finished", "we finished", "i've finished", "i have finished", "i used up",
    "we used up", "remove", "please remove", "i removed", "i gave away", "we gave away",
    "i threw away", "we threw away", "i threw out", "we're out of", "we are out of",
    "i'm out of", "i am out of", "we ran out of", "i ran out of", "we've run out of",
    "we have run out of", "out of", "we've finished", "we have finished", "i've used up",
    "i have used up", "we've used up", "we have used up", "i've removed", "i have removed",
    "i've thrown away", "i have thrown away", "we've thrown away", "we have thrown away",
    "i've given away", "i have given away", "we've given away", "we have given away",
)  # fmt: skip
REMOVE_ALL_SUFFIXES = (
    "is finished", "are finished", "is over", "are over", "is used up", "are used up",
    "is all gone", "are all gone", "has run out", "have run out",
)  # fmt: skip
LIST_OPENERS = (
    "what all items are available in", "what all items are there in", "what all is in",
    "what all is there in", "what all do we have in", "what items are in",
    "what items are there in", "what is available in", "what's available in",
    "what is there in", "what's there in", "what do we have in", "what do i have in",
    "what have we got in", "what is in", "what's in", "what is inside", "what's inside",
    "what is kept in", "what's kept in", "list everything in", "list the items in",
    "list", "what all i have in", "what all we have in", "what all do i have in",
    "what all items do i have in", "what all items do we have in", "what all have i got in",
    "what all have we got in", "what all is kept in", "what all is available in",
    "what i have in", "what we have in", "what have i got in",
)  # fmt: skip
FIND_OPENERS = (
    "where is", "where's", "where are", "where did i keep", "where did i put",
    "where do we keep", "do we have any", "do we have", "do i have any", "do i have",
    "have we got any", "have we got", "is there any", "are there any", "how much",
    "how many", "find", "look for",
)  # fmt: skip
_FIND_TRAILERS = (
    "is left", "are left", "left", "do we have", "do i have", "have we got",
    "is there", "are there", "remaining",
)  # fmt: skip
# "where the ghee is": the item sits between the two halves. Longest end first.
FIND_WRAPS = (
    ("where", "is kept"), ("where", "are kept"), ("where", "is"), ("where", "are"),
)  # fmt: skip

_STOP = {"stop", "cancel", "exit", "quit", "goodbye", "good bye", "bye", "never mind",
         "nevermind", "shut up", "be quiet"}  # fmt: skip
_UNDO = {"undo", "undo that", "undo it", "that's wrong", "that is wrong", "that was wrong",
         "wrong", "take that back", "scratch that", "revert", "revert that"}  # fmt: skip
_CONTINUE = {"continue", "go on", "carry on", "keep going", "are you done"}
_DONE = {"that's all", "that is all", "that's it", "that is it", "nothing", "nothing else",
         "done", "i'm done", "i am done", "all done", "no more", "no that's all",
         "nope that's all", "no thanks", "no thank you"}  # fmt: skip
_HELP = {"help", "help me", "what can you do", "what can i say"}

# Longest first, so "i used up" wins over "i used" and "i took out" over
# "i took".
_OPENERS = sorted(
    [(o, ADD) for o in ADD_OPENERS]
    + [(o, REMOVE) for o in REMOVE_OPENERS]
    + [(o, REMOVE_ALL) for o in REMOVE_ALL_OPENERS]
    + [(o, LIST) for o in LIST_OPENERS]
    + [(o, FIND) for o in FIND_OPENERS],
    key=lambda pair: len(pair[0]),
    reverse=True,
)


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w' ]+", " ", text.lower().replace("’", "'")).split())


def _strip_trailers(words: str) -> str:
    for trailer in _FIND_TRAILERS:
        if words.endswith(" " + trailer):
            return words[: -len(trailer) - 1].strip()
    return words


def classify(text: str) -> tuple[str, str]:
    """``(kind, payload)`` for a sentence.

    The payload is the whole sentence for adding and using up (the model
    reads it, verb included), the place words for LIST, the item words for
    FIND, and "" otherwise.
    """
    said = _plain(text)
    whole = text.strip()

    for phrases, kind in (
        (_STOP, STOP),
        (_UNDO, UNDO),
        (_CONTINUE, CONTINUE),
        (_DONE, DONE),
        (_HELP, HELP),
    ):
        if said in phrases:
            return kind, ""
    if is_yes(said):
        return YES, ""
    if is_no(said):
        return NO, ""

    if any(said.endswith(" " + suffix) for suffix in REMOVE_ALL_SUFFIXES):
        return REMOVE_ALL, whole

    for opener, kind in _OPENERS:
        if said == opener or said.startswith(opener + " "):
            rest = said[len(opener) :].strip()
            if kind in (ADD, REMOVE, REMOVE_ALL):
                return kind, whole
            if kind == FIND:
                return kind, _strip_trailers(rest)
            return kind, rest

    for start, end in FIND_WRAPS:
        if said.startswith(start + " ") and said.endswith(" " + end):
            middle = said[len(start) : -len(end)].strip()
            if middle:
                return FIND, middle

    return NONE, ""
