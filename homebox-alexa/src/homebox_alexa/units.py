"""Units: one spelling for each, and conversion where it makes sense.

Grams and kilos convert, as do millilitres and litres. Anything else
("packet", "bottle") is a counting word that converts only to itself; ""
means a plain count.
"""

_ALIASES = {
    "kg": {"kg", "kgs", "kilo", "kilos", "kilogram", "kilograms", "kilogramme", "kilogrammes"},
    "g": {"g", "gm", "gms", "gram", "grams", "gramme", "grammes"},
    "l": {"l", "ltr", "ltrs", "litre", "litres", "liter", "liters"},
    "ml": {"ml", "mls", "millilitre", "millilitres", "milliliter", "milliliters"},
    # "count": "the eggs count is 39", where the model gave the unit "count".
    "": {"", "piece", "pieces", "pc", "pcs", "item", "items", "unit", "units", "nos", "number"}
    | {"count", "counts"},
}
_CANONICAL = {alias: unit for unit, aliases in _ALIASES.items() for alias in aliases}

# Each measurable unit's dimension and size in that dimension's base unit.
_FACTORS = {"kg": ("mass", 1000.0), "g": ("mass", 1.0), "l": ("volume", 1000.0), "ml": ("volume", 1.0)}

_NAMES = {
    "kg": ("kilo", "kilos"),
    "g": ("gram", "grams"),
    "l": ("litre", "litres"),
    "ml": ("millilitre", "millilitres"),
}


def singular_word(word: str) -> str:
    """A simple, display-safe singular: packets → packet, boxes → box."""
    if len(word) <= 3 or word.endswith("ss"):
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes", "zes")):
        return word[:-2]
    if word.endswith("s"):
        return word[:-1]
    return word


def plural_word(word: str) -> str:
    if word.endswith(("s", "x", "ch", "sh", "z")):
        return word + "es"
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def canonical(unit: str) -> str:
    said = " ".join(unit.lower().replace(".", " ").split())
    if said in _CANONICAL:
        return _CANONICAL[said]
    return singular_word(said)


def convert(quantity: float, from_unit: str, to_unit: str) -> float | None:
    """``quantity`` of ``from_unit`` expressed in ``to_unit``, or None."""
    source, target = canonical(from_unit), canonical(to_unit)
    if source == target:
        return quantity
    if source in _FACTORS and target in _FACTORS:
        (source_dim, source_size), (target_dim, target_size) = _FACTORS[source], _FACTORS[target]
        if source_dim == target_dim:
            return quantity * source_size / target_size
    return None


def is_measure(unit: str) -> bool:
    """True for weights and volumes, which can't sensibly lose "one"."""
    return canonical(unit) in _FACTORS


def spoken(unit: str, quantity: float) -> str:
    """The unit as said aloud for this quantity: kilo, kilos, boxes."""
    unit = canonical(unit)
    if not unit:
        return ""
    one = quantity == 1
    if unit in _NAMES:
        singular, plural = _NAMES[unit]
        return singular if one else plural
    return unit if one else plural_word(unit)
