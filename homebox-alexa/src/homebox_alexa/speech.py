"""Small pieces of spoken English.

Numbers are written as digits: Alexa reads "2 packets" aloud as "two
packets", so the spoken result is the same and the code stays simple.
"""

import re

from .units import spoken


def number(q: float) -> str:
    """A quantity for speech, without float noise: 0.1 + 0.2 is "0.3"."""
    rounded = round(q, 2)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.2f}".rstrip("0").rstrip(".")


def quantity_phrase(name: str, quantity: float, unit: str) -> str:
    """ "2 packets of milk", "6 eggs", "1 kilo of rice"."""
    unit_words = spoken(unit, quantity)
    if not unit_words:
        return f"{number(quantity)} {name}"
    return f"{number(quantity)} {unit_words} of {name}"


def join(parts: list[str]) -> str:
    """ "a", "a and b", "a, b, and c"."""
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def clean(text: str) -> str:
    """Make text safe to speak.

    A stray ampersand makes Alexa reject the entire response, so it becomes
    the word "and" before whitespace is collapsed.
    """
    return " ".join(re.sub(r"&", " and ", text).split())


def sentence(text: str) -> str:
    """Capitalise the first letter, leaving the rest as written."""
    return text[:1].upper() + text[1:]
