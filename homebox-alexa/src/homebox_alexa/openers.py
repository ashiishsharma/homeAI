"""The few words handled without the model.

Everything the user says goes to the model with what the assistant last
asked, except these control words, matched exactly against the whole
utterance. "Continue" must stay here: it is the word that collects the
model's answer, so it can't wait for one. The others keep stage 1's exact
behaviour; worded any other way ("forget that", "I'm good for now"), the
same requests reach the model, which recognises them.
"""

import re

from .engine import is_no, is_yes

STOP = "stop"
UNDO = "undo"
CONTINUE = "continue"
DONE = "done"
HELP = "help"
YES = "yes"
NO = "no"

_STOP = {"stop", "cancel", "exit", "quit", "goodbye", "good bye", "bye", "never mind",
         "nevermind", "shut up", "be quiet"}  # fmt: skip
_UNDO = {"undo", "undo that", "undo it", "that's wrong", "that is wrong", "that was wrong",
         "wrong", "take that back", "scratch that", "revert", "revert that"}  # fmt: skip
_CONTINUE = {"continue", "go on", "carry on", "keep going", "are you done"}
_DONE = {"that's all", "that is all", "that's it", "that is it", "nothing", "nothing else",
         "done", "i'm done", "i am done", "all done", "no more", "no that's all",
         "nope that's all", "no thanks", "no thank you"}  # fmt: skip
_HELP = {"help", "help me", "what can you do", "what can i say"}


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w' ]+", " ", text.lower().replace("’", "'")).split())


def control(text: str) -> str | None:
    """The control word ``text`` is, whole, or None for the model."""
    said = _plain(text)
    if not said:
        return None
    for phrases, kind in (
        (_STOP, STOP),
        (_UNDO, UNDO),
        (_CONTINUE, CONTINUE),
        (_DONE, DONE),
        (_HELP, HELP),
    ):
        if said in phrases:
            return kind
    if is_yes(said):
        return YES
    if is_no(said):
        return NO
    return None
