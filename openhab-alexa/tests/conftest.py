import pytest
import respx

from fakes import OPENHAB_TOKEN, OPENHAB_URL, items
from openhab_alexa.config import Settings
from openhab_alexa.openhab import OpenHABClient


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        skill_id="",
        verify_requests=False,
        endpoint_token="",
        openhab_url=OPENHAB_URL,
        openhab_token=OPENHAB_TOKEN,
    )


@pytest.fixture
def openhab_mock():
    """openHAB's REST API: the items list, and a command route that accepts.

    Tests change a route through its name: ``openhab_mock["items"]`` or
    ``openhab_mock["command"]``.
    """
    with respx.mock(base_url=OPENHAB_URL, assert_all_called=False) as mock:
        mock.get("/rest/items", name="items").respond(json=items())
        mock.post(path__regex=r"^/rest/items/[^/]+$", name="command").respond(200)
        yield mock


@pytest.fixture
def oh(settings: Settings) -> OpenHABClient:
    return OpenHABClient(settings)
