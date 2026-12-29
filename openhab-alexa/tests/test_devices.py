"""Matching what Alexa heard to a device's spoken name."""

import pytest

from openhab_alexa.devices import compact, find
from openhab_alexa.openhab import Device

GEYSER = Device("G", "Home Geyser", "ON")
LIGHT = Device("L", "Drive Way Light", "OFF")
HOUSE = [GEYSER, LIGHT]


@pytest.mark.parametrize(
    "said", ["geyser", "the geyser", "home geyser", "Home Geyser.", "my geyser", "Geyser"]
)
def test_the_geyser(said):
    assert find(said, HOUSE) == [GEYSER]


@pytest.mark.parametrize(
    "said", ["driveway light", "drive way light", "Drive-Way Light", "the driveway light", "light"]
)
def test_the_driveway_light(said):
    assert find(said, HOUSE) == [LIGHT]


@pytest.mark.parametrize("said", ["fan", "", "   ", "the", "ge"])
def test_nothing_matches(said):
    """Too short to mean anything ("ge" is inside "geyser"), or unknown."""
    assert find(said, HOUSE) == []


def test_a_shared_word_matches_both():
    porch = Device("P", "Porch Light", "OFF")
    assert find("light", [porch, LIGHT]) == [porch, LIGHT]


def test_an_exact_name_beats_a_partial_one():
    porch = Device("P", "Porch Light", "OFF")
    porch_lights = Device("PL", "Porch Light Strip", "OFF")
    assert find("porch light", [porch_lights, porch]) == [porch]


def test_compact():
    assert compact("The Drive-Way  Light.") == "drivewaylight"
    assert compact("theatre") == "theatre"  # "the" is a word, not a prefix
