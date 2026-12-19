from homebox_alexa.speech import clean, join, number, quantity_phrase


def test_number_rounds_float_noise():
    assert number(0.1 + 0.2) == "0.3"
    assert number(0.3 + 0.2) == "0.5"
    assert number(2.0) == "2"
    assert number(1.5) == "1.5"


def test_quantity_phrase():
    assert quantity_phrase("milk", 2, "packet") == "2 packets of milk"
    assert quantity_phrase("eggs", 6, "") == "6 eggs"
    assert quantity_phrase("rice", 1, "kg") == "1 kilo of rice"


def test_join():
    assert join([]) == ""
    assert join(["a"]) == "a"
    assert join(["a", "b"]) == "a and b"
    assert join(["a", "b", "c"]) == "a, b, and c"


def test_spec_read_back_example():
    phrases = [quantity_phrase("milk", 2, "packet"), quantity_phrase("eggs", 6, "")]
    assert join(phrases) == "2 packets of milk and 6 eggs"


def test_clean():
    """A stray ampersand makes Alexa reject the whole response."""
    assert clean("salt & pepper") == "salt and pepper"
    assert clean("  two   spaces ") == "two spaces"
