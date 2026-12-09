from advanced_home_ai.search import as_context, needs_fresh_info


def test_detects_time_sensitive_questions():
    assert needs_fresh_info("what is the weather today")
    assert needs_fresh_info("who won the match")
    assert needs_fresh_info("what is the latest news")


def test_ignores_general_knowledge():
    assert not needs_fresh_info("what is the capital of France")
    assert not needs_fresh_info("tell me a joke")


def test_marker_must_be_a_whole_word():
    # "current" should not fire on "currently" substrings inside other words.
    assert not needs_fresh_info("explain ocean currents")
    assert not needs_fresh_info("who is the newscaster")


def test_context_omits_results_without_bodies():
    assert as_context([{"title": "T", "body": ""}]) == ""


def test_context_renders_results():
    context = as_context([{"title": "Weather", "body": "Sunny, 24 degrees."}])
    assert "- Weather: Sunny, 24 degrees." in context
