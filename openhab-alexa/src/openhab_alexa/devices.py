"""Which device a phrase names.

Alexa's transcript and the name typed into openHAB often disagree on spaces
("driveway" against "Drive Way"), so names are compared with the spaces
removed. A phrase may also be part of a name ("geyser" for "Home Geyser").
"""

import re

from .openhab import Device

_ARTICLES = frozenset({"the", "my", "a", "an"})
# A partial match on fewer letters than this would match almost anything.
_MIN_PARTIAL = 3


def compact(phrase: str) -> str:
    """Lowercase, punctuation dropped, a leading article dropped, no spaces."""
    words = re.sub(r"[^a-z0-9]+", " ", phrase.lower()).split()
    if words and words[0] in _ARTICLES:
        words = words[1:]
    return "".join(words)


def find(phrase: str, devices: list[Device]) -> list[Device]:
    """The devices the phrase names: exact matches if there are any, else
    the devices whose name contains it. Empty when nothing matches."""
    said = compact(phrase)
    if not said:
        return []
    exact = [d for d in devices if compact(d.name) == said]
    if exact:
        return exact
    if len(said) < _MIN_PARTIAL:
        return []
    return [d for d in devices if said in compact(d.name)]
