import fakeredis
import pytest

from homebox_alexa.config import Settings
from homebox_alexa.jobs import JobStore


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        skill_id="",
        verify_requests=False,
        first_wait_s=0.2,
        followup_wait_s=0.2,
        progressive_response=False,
        llm_url="http://llm.test/v1",
        llm_api_key="k",
        homebox_url="http://hb.test",
        homebox_api_key="hb_test",
    )


@pytest.fixture
def store(settings: Settings) -> JobStore:
    return JobStore(settings, client=fakeredis.FakeRedis(decode_responses=True))


@pytest.fixture
def hb():
    from fakes import household

    return household()
