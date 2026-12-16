"""Follow-up answers are parsed locally: they never wait behind the model.

Alexa may transcribe a number as digits or as words, so both must work.
"""

import pytest

from homebox_alexa.amounts import Amount, parse_amount, parse_number


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("200 grams", Amount(200, "g")),
        ("two hundred grams", Amount(200, "g")),
        ("half a kilo", Amount(0.5, "kg")),
        ("1.5 litres", Amount(1.5, "l")),
        ("one and a half kilos", Amount(1.5, "kg")),
        ("two", Amount(2, "")),
        ("a packet", Amount(1, "packet")),
        ("all of it", Amount(0, "", everything=True)),
        ("everything", Amount(0, "", everything=True)),
        ("some", None),
        ("blue", None),
    ],
)
def test_parse_amount_table(text, expected):
    assert parse_amount(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("twelve", 12),
        ("3", 3),
        ("a", 1),
        ("twenty five", 25),
        ("two hundred and fifty", 250),
        ("none", None),
    ],
)
def test_parse_number(text, expected):
    assert parse_number(text) == expected
