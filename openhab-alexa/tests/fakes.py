"""openHAB as the tests see it: the items list, the way the REST API returns it."""

import copy

OPENHAB_URL = "http://openhab.test"
OPENHAB_TOKEN = "oh.test-token"

GEYSER = "ESP32HomeGeyserSwitch"
LIGHT = "ESP32ACRelayX1LightSwitch"


def alexa_switch(item: str, name: str, state: str, value: str = "Switchable") -> dict:
    """An item as GET /rest/items?metadata=alexa returns it. Like the real
    ones, the label is the bare item name; the spoken name is in the
    metadata's config."""
    return {
        "link": f"{OPENHAB_URL}/rest/items/{item}",
        "state": state,
        "editable": False,
        "type": "Switch",
        "name": item,
        "label": item,
        "category": "",
        "tags": [],
        "groupNames": [],
        "metadata": {"alexa": {"value": value, "config": {"name": name, "description": name}}},
    }


_ITEMS = [
    alexa_switch(GEYSER, "Home Geyser", "ON", value="WaterHeater"),
    alexa_switch(LIGHT, "Drive Way Light", "OFF", value="Light"),
    # Tagged for Alexa, but not a switch: never offered.
    {
        "state": "42",
        "type": "Number",
        "name": "UndergroundTankLevel",
        "label": "Underground Tank Level",
        "metadata": {"alexa": {"value": "RangeController.rangeValue", "config": {}}},
    },
    # A switch, but not tagged for Alexa: never offered.
    {"state": "OFF", "type": "Switch", "name": "PorchFan", "label": "Porch Fan"},
    {"state": "OFF", "type": "Switch", "name": "SpareRelay", "label": "Spare", "metadata": {}},
]


def items() -> list[dict]:
    """A fresh copy, so a test can change one without touching the next."""
    return copy.deepcopy(_ITEMS)
