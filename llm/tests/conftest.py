import fakeredis
import pytest

from alexa_ollama.config import Settings
from alexa_ollama.jobs import JobStore


@pytest.fixture
def settings() -> Settings:
    return Settings(
        skill_id="",
        verify_requests=False,
        search_enabled=False,
        history_turns=2,
        first_wait_s=0.1,
        followup_wait_s=0.1,
        speech_chunk_chars=100,
    )


@pytest.fixture
def store(settings: Settings) -> JobStore:
    return JobStore(settings, client=fakeredis.FakeRedis(decode_responses=True))
