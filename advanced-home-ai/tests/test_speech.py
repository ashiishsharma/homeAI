from advanced_home_ai.speech import FALLBACK, split_for_speech, to_speech


def test_strips_markdown_and_urls():
    raw = "**Paris** is the capital. See https://example.com/x for more."
    assert to_speech(raw, truncated=False) == "Paris is the capital. See for more."


def test_truncated_output_drops_partial_sentence():
    raw = "Paris is the capital of France. It sits on the Sei"
    assert to_speech(raw, truncated=True) == "Paris is the capital of France."


def test_complete_output_keeps_trailing_fragment():
    raw = "Paris is the capital of France"
    assert to_speech(raw, truncated=False) == "Paris is the capital of France"


def test_truncated_before_any_sentence_end_is_kept():
    # Better to say something partial than nothing at all.
    raw = "The answer is probably"
    assert to_speech(raw, truncated=True) == "The answer is probably"


def test_removes_think_block():
    raw = "<think>the user wants trivia</think> The answer is four."
    assert to_speech(raw, truncated=False) == "The answer is four."


def test_ampersand_is_spoken():
    assert to_speech("Bell & Howell", truncated=False) == "Bell and Howell"


def test_empty_output_falls_back():
    assert to_speech("   ", truncated=True) == FALLBACK


def test_short_answer_is_a_single_chunk():
    assert split_for_speech("Short answer.", limit=100) == ["Short answer."]


def test_long_answer_splits_on_sentence_boundaries_losing_nothing():
    sentences = [f"Sentence {i} here." for i in range(40)]
    text = " ".join(sentences)

    chunks = split_for_speech(text, limit=100)

    assert len(chunks) > 1
    assert all(len(c) <= 100 for c in chunks)
    assert " ".join(chunks) == text
    # Boundaries land at the end of a sentence, not mid-thought.
    assert all(c.endswith(".") for c in chunks)


def test_a_single_oversized_sentence_is_split_on_words():
    text = " ".join(["word"] * 200)

    chunks = split_for_speech(text, limit=50)

    assert all(len(c) <= 50 for c in chunks)
    assert " ".join(chunks) == text


def test_empty_answer_falls_back():
    assert split_for_speech("   ", limit=100) == [FALLBACK]
