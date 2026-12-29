"""The openHAB client: which items count as devices, and what goes on the wire."""

import httpx
import pytest

from fakes import GEYSER, LIGHT, OPENHAB_TOKEN, alexa_switch
from openhab_alexa.openhab import OpenHABUnavailable


def test_devices_are_alexa_switches_named_from_metadata(oh, openhab_mock):
    devices = oh.devices()

    assert [(d.item, d.name, d.state) for d in devices] == [
        (GEYSER, "Home Geyser", "ON"),
        (LIGHT, "Drive Way Light", "OFF"),
    ]
    assert openhab_mock["items"].calls.last.request.url.params["metadata"] == "alexa"


def test_every_call_sends_the_token_and_accept_any(oh, openhab_mock):
    """openHAB 5.1 answers 400 to some combined Accept headers, so */*."""
    oh.devices()
    oh.command(GEYSER, "ON")

    assert len(openhab_mock.calls) == 2
    for call in openhab_mock.calls:
        assert call.request.headers["Authorization"] == f"Bearer {OPENHAB_TOKEN}"
        assert call.request.headers["Accept"] == "*/*"


@pytest.mark.parametrize(
    ("config", "label", "expected"),
    [
        (None, "Geyser Label", "Geyser Label"),
        ({"name": ""}, "Geyser Label", "Geyser Label"),
        ({"name": "  "}, "", GEYSER),
    ],
)
def test_name_falls_back_to_label_then_item_name(oh, openhab_mock, config, label, expected):
    item = alexa_switch(GEYSER, "unused", "ON")
    item["label"] = label
    if config is None:
        del item["metadata"]["alexa"]["config"]
    else:
        item["metadata"]["alexa"]["config"] = config
    openhab_mock["items"].respond(json=[item])

    assert [d.name for d in oh.devices()] == [expected]


def test_command_posts_plain_text(oh, openhab_mock):
    oh.command(GEYSER, "ON")

    request = openhab_mock["command"].calls.last.request
    assert request.method == "POST"
    assert request.url.path == f"/rest/items/{GEYSER}"
    assert request.content == b"ON"
    assert request.headers["Content-Type"].startswith("text/plain")


def _connect_error(request):
    raise httpx.ConnectError("refused", request=request)


def _timeout(request):
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    ("route", "kwargs"),
    [
        ("items", {"side_effect": _connect_error}),
        ("items", {"side_effect": _timeout}),
        ("items", {"return_value": httpx.Response(401)}),
        ("items", {"return_value": httpx.Response(500)}),
        ("items", {"return_value": httpx.Response(200, text="<html>login</html>")}),
        ("items", {"return_value": httpx.Response(200, json={"not": "a list"})}),
        ("command", {"return_value": httpx.Response(404)}),
        ("command", {"side_effect": _connect_error}),
    ],
)
def test_failures_are_unavailable(oh, openhab_mock, route, kwargs):
    openhab_mock[route].mock(**kwargs)

    with pytest.raises(OpenHABUnavailable) as caught:
        if route == "items":
            oh.devices()
        else:
            oh.command(GEYSER, "ON")
    # Logged by callers, so it must never carry the credential.
    assert OPENHAB_TOKEN not in str(caught.value)
