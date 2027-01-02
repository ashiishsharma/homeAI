import pytest

from homebox_alexa.units import canonical, convert, is_measure, spoken


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("kilo", "kg"),
        ("Kilos", "kg"),
        ("kg", "kg"),
        ("kilograms", "kg"),
        ("gram", "g"),
        ("grams", "g"),
        ("g", "g"),
        ("gms", "g"),
        ("litre", "l"),
        ("liters", "l"),
        ("l", "l"),
        ("ml", "ml"),
        ("millilitres", "ml"),
        ("", ""),
        ("piece", ""),
        ("pieces", ""),
        # "the eggs count is 39": the model gave the unit "count".
        ("count", ""),
        ("counts", ""),
        ("packets", "packet"),
        ("boxes", "box"),
        ("bottle", "bottle"),
    ],
)
def test_canonical_table(said, expected):
    assert canonical(said) == expected


def test_convert():
    assert convert(500, "g", "kg") == 0.5
    assert convert(1, "l", "ml") == 1000
    assert convert(2, "packets", "packet") == 2
    assert convert(1, "l", "packet") is None
    assert convert(1, "kg", "l") is None


def test_is_measure():
    assert all(is_measure(u) for u in ("kg", "g", "l", "ml", "kilos"))
    assert not is_measure("packet")
    assert not is_measure("")


@pytest.mark.parametrize(
    ("unit", "quantity", "expected"),
    [
        ("kg", 1, "kilo"),
        ("kg", 2, "kilos"),
        ("l", 1, "litre"),
        ("box", 2, "boxes"),
        ("packet", 2, "packets"),
        ("g", 200, "grams"),
    ],
)
def test_spoken(unit, quantity, expected):
    assert spoken(unit, quantity) == expected
