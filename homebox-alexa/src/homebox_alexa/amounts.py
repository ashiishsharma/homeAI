"""Amounts spoken in follow-up answers, parsed locally.

Answers to "How much rice did you use?" or "How many packets is a litre?"
never go to the model: they must keep working when the M1 Pro is down, and
they never wait behind a model job. Alexa may transcribe a number as digits
("200 grams") or as words ("two hundred grams"), so both are read.
"""

import re
from dataclasses import dataclass

from .units import canonical

_SMALL = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "dozen": 12,
}  # fmt: skip
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}  # fmt: skip
_DIGITS = re.compile(r"\d+(?:\.\d+)?")
_EVERYTHING = {
    "all",
    "all of it",
    "all of them",
    "everything",
    "the whole thing",
    "the lot",
    "whole thing",
}
# Words that can sit between a number and its unit, or after it.
# "now", "left" and "remaining" answer "How many … do you have now?" ("39
# now"), and are never a unit.
_FILLER = {"a", "an", "of", "the", "please", "only", "just", "about", "around", "it", "them",
           "now", "left", "remaining"}  # fmt: skip
# Words an answer can start with before its amount: "I used two hundred
# grams", "about 200 grams", "I think two", "it's two". Never "a" or "half",
# which are amounts themselves.
_LEAD = {
    "i", "we", "i've", "we've", "i'd", "have", "had", "used", "use", "took", "take",
    "out", "think", "guess", "say", "it's", "its", "it", "them", "is", "was", "that's",
    "thats", "about", "around", "roughly", "approximately", "maybe", "probably", "just",
    "only", "like", "um", "uh", "er", "so", "well", "nearly", "almost", "oh", "hmm",
}  # fmt: skip
# With no number, any of these means the whole item: "I finished it".
_GONE = {"finished", "everything", "all", "whole", "lot"}


@dataclass
class Amount:
    quantity: float
    unit: str = ""
    # "all of it": the whole item is gone, whatever the stored amount.
    everything: bool = False


def _tokens(text: str) -> list[str]:
    return re.sub(r"[^\w.' ]+", " ", text.lower().replace("-", " ")).split()


def _past_filler(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens) and tokens[i] in _LEAD:
        i += 1
    return tokens[i:]


def _is_number_word(token: str) -> bool:
    return token in _SMALL or token in _TENS


def _leading_number(tokens: list[str]) -> tuple[float | None, int]:
    """The number the tokens start with, and how many tokens it used."""
    total = current = 0.0
    got = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if _DIGITS.fullmatch(token) and not got:
            current = float(token)
        elif token in _SMALL:
            current += _SMALL[token]
        elif token in _TENS:
            current += _TENS[token]
        elif token == "hundred" and got:
            current *= 100
        elif token == "thousand" and got:
            total, current = total + current * 1000, 0.0
        elif token == "and" and got and i + 1 < len(tokens) and _is_number_word(tokens[i + 1]):
            pass  # "two hundred and fifty"
        else:
            break
        got = True
        i += 1

    rest = tokens[i:]
    if got:
        value = total + current
        if rest[:3] == ["and", "a", "half"]:
            return value + 0.5, i + 3
        if rest[:3] == ["and", "a", "quarter"]:
            return value + 0.25, i + 3
        return value, i

    if rest[:1] == ["half"]:
        return 0.5, 1
    if rest[:2] in (["a", "half"], ["an", "half"]):
        return 0.5, 2
    if rest[:1] == ["quarter"]:
        return 0.25, 1
    if rest[:2] == ["a", "quarter"]:
        return 0.25, 2
    if rest[:1] in (["a"], ["an"]):
        return 1.0, 1
    return None, 0


def parse_number(text: str) -> float | None:
    """The number a reply starts with: "twelve", "3", "a", "two packets"."""
    value, _ = _leading_number(_past_filler(_tokens(text)))
    return value


def parse_amount(text: str) -> Amount | None:
    """An amount with its unit: "half a kilo" is 0.5 kg; "two" is 2 of nothing."""
    tokens = _past_filler(_tokens(text))
    if " ".join(tokens) in _EVERYTHING:
        return Amount(0, "", everything=True)

    value, used = _leading_number(tokens)
    if value is None:
        if _GONE & set(tokens):
            return Amount(0, "", everything=True)
        return None

    unit = ""
    for token in tokens[used:]:
        if token in _FILLER:
            continue
        unit = canonical(token)
        break
    return Amount(value, unit)
