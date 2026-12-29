"""Every turn of the conversation, through the real ask-sdk dispatch."""

import pytest
from ask_sdk_core.exceptions import AskSdkException

from envelopes import dispatch, intent, launch, session_ended
from fakes import GEYSER, LIGHT, alexa_switch
from openhab_alexa.openhab import OpenHABClient
from openhab_alexa.skill import (
    DEVICE_SLOT,
    STATUS_INTENT,
    TURN_OFF_INTENT,
    TURN_ON_INTENT,
    build_skill,
    join_names,
)

UNREACHABLE = "I can't reach openHAB right now."
LAUNCH = (
    "Home Switch here. I can switch Home Geyser and Drive Way Light, "
    "or tell you if one is on. What would you like?"
)


@pytest.fixture
def skill(settings, oh):
    return build_skill(settings, oh)


def say(skill, name, device=None, **kwargs):
    return dispatch(skill, intent(name, {DEVICE_SLOT: device}, **kwargs))


def commands(openhab_mock) -> list[tuple[str, bytes]]:
    return [
        (call.request.url.path.rsplit("/", 1)[-1], call.request.content)
        for call in openhab_mock["command"].calls
    ]


# --- switching ------------------------------------------------------------


def test_turn_on(skill, openhab_mock):
    turn = say(skill, TURN_ON_INTENT, "the driveway light")

    assert turn.speech == "Turned on Drive Way Light."
    assert turn.ends_session
    assert commands(openhab_mock) == [(LIGHT, b"ON")]


def test_turn_off(skill, openhab_mock):
    turn = say(skill, TURN_OFF_INTENT, "geyser")

    assert turn.speech == "Turned off Home Geyser."
    assert turn.ends_session
    assert commands(openhab_mock) == [(GEYSER, b"OFF")]


def test_already_on_still_sends_the_command(skill, openhab_mock):
    """openHAB's state can be stale, and ON to a relay that's on is harmless."""
    turn = say(skill, TURN_ON_INTENT, "geyser")

    assert turn.speech == "Home Geyser was already on."
    assert turn.ends_session
    assert commands(openhab_mock) == [(GEYSER, b"ON")]


def test_already_off(skill, openhab_mock):
    turn = say(skill, TURN_OFF_INTENT, "driveway light")

    assert turn.speech == "Drive Way Light was already off."
    assert commands(openhab_mock) == [(LIGHT, b"OFF")]


def test_resolved_value_is_tried_first(skill, openhab_mock):
    turn = say(skill, TURN_OFF_INTENT, "water heater", resolved={DEVICE_SLOT: "home geyser"})

    assert turn.speech == "Turned off Home Geyser."


def test_unresolved_value_falls_back_to_the_words(skill, openhab_mock):
    turn = say(skill, TURN_OFF_INTENT, "geyser", unresolved=(DEVICE_SLOT,))

    assert turn.speech == "Turned off Home Geyser."


# --- status ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("device", "expected"),
    [("the geyser", "Home Geyser is on."), ("driveway light", "Drive Way Light is off.")],
)
def test_status(skill, openhab_mock, device, expected):
    turn = say(skill, STATUS_INTENT, device)

    assert turn.speech == expected
    assert turn.ends_session
    assert commands(openhab_mock) == []


@pytest.mark.parametrize("state", ["NULL", "UNDEF"])
def test_status_unknown_is_never_said_as_off(skill, openhab_mock, state):
    openhab_mock["items"].respond(json=[alexa_switch(GEYSER, "Home Geyser", state)])

    turn = say(skill, STATUS_INTENT, "geyser")

    assert turn.speech == "openHAB doesn't know whether Home Geyser is on right now."
    assert turn.ends_session


# --- asking again ---------------------------------------------------------


def test_unknown_device_lists_the_devices_and_listens(skill, openhab_mock):
    turn = say(skill, TURN_ON_INTENT, "fan")

    assert turn.speech == (
        "I don't know a device called fan. I can switch Home Geyser and Drive Way Light. "
        "Which one? Say, for example, turn on Home Geyser."
    )
    assert turn.listens
    assert commands(openhab_mock) == []


def test_two_matches_ask_which(skill, openhab_mock):
    openhab_mock["items"].respond(
        json=[
            alexa_switch("PorchLight", "Porch Light", "OFF"),
            alexa_switch(LIGHT, "Drive Way Light", "OFF"),
        ]
    )

    turn = say(skill, TURN_ON_INTENT, "light")

    # The answer must be a whole request: a bare name matches no intent reliably.
    assert turn.speech == (
        "Did you mean Porch Light or Drive Way Light? Say, for example, turn on Porch Light."
    )
    assert turn.listens
    assert commands(openhab_mock) == []


@pytest.mark.parametrize(
    ("name", "example"),
    [
        (TURN_ON_INTENT, "turn on Home Geyser"),
        (TURN_OFF_INTENT, "turn off Home Geyser"),
        (STATUS_INTENT, "is Home Geyser on"),
    ],
)
def test_no_device_said(skill, openhab_mock, name, example):
    turn = say(skill, name, None)

    assert turn.speech == f"Which device? For example, say {example}."
    assert turn.listens
    assert commands(openhab_mock) == []


# --- openHAB failing --------------------------------------------------------


@pytest.mark.parametrize("name", [TURN_ON_INTENT, STATUS_INTENT])
def test_openhab_down(skill, openhab_mock, name):
    openhab_mock["items"].respond(503)

    turn = say(skill, name, "geyser")

    assert turn.speech == UNREACHABLE
    assert turn.ends_session


def test_command_refused(skill, openhab_mock):
    """The item went away between the list and the command."""
    openhab_mock["command"].respond(404)

    turn = say(skill, TURN_OFF_INTENT, "geyser")

    assert turn.speech == UNREACHABLE
    assert turn.ends_session


def test_no_devices_tagged(skill, openhab_mock):
    openhab_mock["items"].respond(json=[])

    for turn in (say(skill, TURN_ON_INTENT, "geyser"), dispatch(skill, launch())):
        assert turn.speech == "openHAB has no switches set up for Alexa."
        assert turn.ends_session


def test_names_are_escaped_for_ssml(skill, openhab_mock):
    openhab_mock["items"].respond(json=[alexa_switch("TJ", "Tom & Jerry", "ON")])

    turn = say(skill, STATUS_INTENT, "tom and jerry")
    assert (
        turn.speech == "I don't know a device called tom and jerry. I can switch Tom &amp; Jerry. "
        "Which one? Say, for example, is Tom &amp; Jerry on."
    )

    turn = say(skill, STATUS_INTENT, "tom & jerry")
    assert turn.speech == "Tom &amp; Jerry is on."


# --- opening, help, closing -----------------------------------------------


def test_launch_names_the_devices_and_listens(skill, openhab_mock):
    turn = dispatch(skill, launch())

    assert turn.speech == LAUNCH
    assert turn.listens


def test_launch_with_openhab_down_still_answers(skill, openhab_mock):
    openhab_mock["items"].respond(503)

    turn = dispatch(skill, launch())

    assert turn.speech == (
        "Home Switch here. I can turn a device on or off, or tell you if one is on. "
        "What would you like?"
    )
    assert turn.listens


def test_help(skill, openhab_mock):
    turn = dispatch(skill, intent("AMAZON.HelpIntent"))

    assert turn.speech == (
        "I can switch Home Geyser and Drive Way Light, or tell you if one is on. "
        "For example, say turn on Home Geyser, or is Home Geyser on. What would you like?"
    )
    assert turn.listens


@pytest.mark.parametrize(
    "name", ["AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.NavigateHomeIntent"]
)
def test_stop(skill, openhab_mock, name):
    turn = dispatch(skill, intent(name))

    assert turn.speech == "Okay."
    assert turn.ends_session


def test_fallback(skill, openhab_mock):
    turn = dispatch(skill, intent("AMAZON.FallbackIntent"))

    assert turn.speech.startswith("Sorry, I can only turn a device on or off")
    assert turn.listens


def test_session_ended_says_nothing(skill, openhab_mock):
    assert dispatch(skill, session_ended()).speech == ""


def test_an_unexpected_error_ends_politely(settings, openhab_mock, monkeypatch):
    oh = OpenHABClient(settings)
    monkeypatch.setattr(oh, "devices", lambda: 1 / 0)

    turn = say(build_skill(settings, oh), TURN_ON_INTENT, "geyser")

    assert turn.speech == "Sorry, something went wrong."
    assert turn.ends_session


def test_skill_id_rejects_another_skills_envelope(settings, oh, openhab_mock):
    settings.skill_id = "amzn1.ask.skill.this-one"
    with pytest.raises(AskSdkException):
        dispatch(build_skill(settings, oh), launch())
    assert openhab_mock.calls.call_count == 0


def test_join_names():
    assert join_names(["A"]) == "A"
    assert join_names(["A", "B"]) == "A and B"
    assert join_names(["A", "B", "C"]) == "A, B and C"
    assert join_names(["A", "B"], "or") == "A or B"
