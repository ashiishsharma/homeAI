import pytest

from advanced_home_ai.agent import Agent, trim_history
from advanced_home_ai.config import Settings


class StubClient:
    """Records the prompt it was handed and replays a canned reply."""

    def __init__(self, reply: str = "An answer.", truncated: bool = False) -> None:
        self.reply = reply
        self.truncated = truncated
        self.messages = None

    def stream_chat(self, messages, deadline, num_predict=None):
        self.messages = list(messages)
        return self.reply, self.truncated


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


def test_trim_history_keeps_the_most_recent_exchanges():
    history = [{"role": "user", "content": str(i)} for i in range(10)]
    assert trim_history(history, 2) == history[-4:]
