import logging

import pytest

from advanced_home_ai.agent import Agent, trim_history
from advanced_home_ai.config import Settings
from advanced_home_ai.llm_client import Completion


class StubClient:
    """Records the prompt it was handed and replays a canned outcome."""

    def __init__(self, reply: str = "An answer.", outcome: Completion | None = None) -> None:
        self.outcome = outcome or Completion(reply, routed_via="groq/llama-3.3-70b")
        self.messages = None

    def stream_chat(self, messages, deadline):
        self.messages = list(messages)
        return self.outcome


@pytest.fixture
def agent_settings() -> Settings:
    return Settings(search_enabled=False, history_turns=2)


def test_answer_returns_cleaned_speech(agent_settings):
    agent = Agent(agent_settings, StubClient(reply="**Four.**"))
    assert agent.answer("what is two plus two", []) == "Four."


def test_history_is_replayed_into_the_prompt(agent_settings):
    client = StubClient()
    agent = Agent(agent_settings, client)
    prior = [
        {"role": "user", "content": "who wrote Dune"},
        {"role": "assistant", "content": "Frank Herbert."},
    ]

    agent.answer("when", prior)

    assert [m["role"] for m in client.messages] == ["system", "user", "assistant", "user"]
    assert client.messages[-1]["content"] == "when"


def test_long_answers_are_not_shortened(agent_settings):
    """The worker has no UX deadline, so a complete reply passes through whole."""
    long_reply = " ".join(f"Sentence number {i}." for i in range(400))
    agent = Agent(agent_settings, StubClient(reply=long_reply))

    assert agent.answer("explain everything", []) == long_reply


def test_search_context_is_added_for_time_sensitive_questions(monkeypatch):
    from advanced_home_ai import search as web

    monkeypatch.setattr(
        web, "search", lambda q, n, t: [{"title": "Forecast", "body": "Rain later."}]
    )
    client = StubClient()
    agent = Agent(Settings(search_enabled=True), client)

    agent.answer("what is the weather today", [])

    assert any("Rain later." in m["content"] for m in client.messages)


def test_search_is_skipped_for_general_knowledge(monkeypatch):
    from advanced_home_ai import search as web

    def fail(*args, **kwargs):
        raise AssertionError("search should not run for a general-knowledge question")

    monkeypatch.setattr(web, "search", fail)
    agent = Agent(Settings(search_enabled=True), StubClient())

    agent.answer("what is the capital of France", [])


QUOTA_EXHAUSTED = Completion(
    "Paris is",
    failed=True,
    reason="HTTP 429: All providers are rate limited",
    fallback_trail="groq/llama-3.3-70b:429,cerebras/qwen-3:429",
)


def test_a_failed_request_is_spoken_as_the_service_being_unavailable(agent_settings):
    """Not the generic "couldn't come up with an answer", which sounds like
    the question was the problem; and never the partial text of a reply
    that broke off."""
    agent = Agent(agent_settings, StubClient(outcome=QUOTA_EXHAUSTED))

    assert agent.answer("what is the capital of France", []) == (
        "The AI service isn't available right now. Please try again in a little while."
    )


def test_a_failed_request_is_logged_as_a_failure_not_as_cut_short(agent_settings, caplog):
    agent = Agent(agent_settings, StubClient(outcome=QUOTA_EXHAUSTED))

    with caplog.at_level(logging.INFO):
        agent.answer("what is the capital of France", [])

    assert "CUT SHORT" not in caplog.text
    assert "HTTP 429" in caplog.text
    assert "groq/llama-3.3-70b:429,cerebras/qwen-3:429" in caplog.text


def test_provider_output_cap_is_logged_as_such(agent_settings, caplog):
    capped = Completion("A long answer that stops here. And then", truncated=True, reason="length")
    agent = Agent(agent_settings, StubClient(outcome=capped))

    with caplog.at_level(logging.INFO):
        speech = agent.answer("explain everything", [])

    assert speech == "A long answer that stops here."
    assert "output cap" in caplog.text
    assert "JOB_BUDGET_S" not in caplog.text


def test_backstop_truncation_still_points_at_the_job_budget(agent_settings, caplog):
    runaway = Completion("One. Two. Thr", truncated=True, reason="deadline")
    agent = Agent(agent_settings, StubClient(outcome=runaway))

    with caplog.at_level(logging.INFO):
        speech = agent.answer("count forever", [])

    assert speech == "One. Two."
    assert "JOB_BUDGET_S" in caplog.text


def test_the_answering_provider_is_logged(agent_settings, caplog):
    agent = Agent(agent_settings, StubClient(reply="Paris."))

    with caplog.at_level(logging.INFO):
        agent.answer("what is the capital of France", [])

    assert "groq/llama-3.3-70b" in caplog.text


def test_trim_history_keeps_the_most_recent_exchanges():
    history = [{"role": "user", "content": str(i)} for i in range(10)]
    assert trim_history(history, 2) == history[-4:]


def test_a_cut_off_stream_is_not_blamed_on_the_job_budget(agent_settings, caplog):
    cut = Completion("One full sentence. Half a", truncated=True, reason="incomplete")
    agent = Agent(agent_settings, StubClient(outcome=cut))

    with caplog.at_level(logging.INFO):
        speech = agent.answer("tell me something", [])

    assert speech == "One full sentence."
    assert "stream ended early" in caplog.text
    assert "JOB_BUDGET_S" not in caplog.text
