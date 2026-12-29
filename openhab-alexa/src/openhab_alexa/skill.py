"""The intent handlers: switch a device on or off, or say whether it's on.

Every request reads the devices from openHAB afresh, so an item tagged for
Alexa there is switchable here without a code change. A turn either answers
and ends the session, or asks again and listens once for a whole new
request. There is no dialog model and no slot elicitation.
"""

import logging
from collections.abc import Callable
from xml.sax.saxutils import escape

from ask_sdk_core.dispatch_components import AbstractExceptionHandler, AbstractRequestHandler
from ask_sdk_core.handler_input import HandlerInput
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.utils import is_intent_name, is_request_type

from .config import Settings
from .devices import find
from .openhab import Device, OpenHABClient, OpenHABUnavailable

log = logging.getLogger(__name__)

TURN_ON_INTENT = "TurnOnIntent"
TURN_OFF_INTENT = "TurnOffIntent"
STATUS_INTENT = "StatusIntent"
DEVICE_SLOT = "device"
DEVICE_TYPE = "DEVICE"
CUSTOM_INTENTS = frozenset({TURN_ON_INTENT, TURN_OFF_INTENT, STATUS_INTENT})

HELP_INTENT = "AMAZON.HelpIntent"
STOP_INTENT = "AMAZON.StopIntent"
CANCEL_INTENT = "AMAZON.CancelIntent"
NAVIGATE_HOME_INTENT = "AMAZON.NavigateHomeIntent"
FALLBACK_INTENT = "AMAZON.FallbackIntent"
BUILT_IN_INTENTS = frozenset(
    {HELP_INTENT, STOP_INTENT, CANCEL_INTENT, NAVIGATE_HOME_INTENT, FALLBACK_INTENT}
)

ON, OFF = "ON", "OFF"

REPROMPT = "What would you like?"
WHAT_IT_DOES = "or tell you if one is on."
WELCOME = f"Home Switch here. I can switch {{names}}, {WHAT_IT_DOES} {REPROMPT}"
WELCOME_BLIND = f"Home Switch here. I can turn a device on or off, {WHAT_IT_DOES} {REPROMPT}"
HELP = (
    f"I can switch {{names}}, {WHAT_IT_DOES} "
    f"For example, say turn on {{first}}, or is {{first}} on. {REPROMPT}"
)
HELP_BLIND = f"I can turn a device on or off, {WHAT_IT_DOES} {REPROMPT}"
FALLBACK = f"Sorry, I can only turn a device on or off, {WHAT_IT_DOES} {REPROMPT}"
UNREACHABLE = "I can't reach openHAB right now."
NO_DEVICES = "openHAB has no switches set up for Alexa."
GOODBYE = "Okay."
ERROR = "Sorry, something went wrong."


def join_names(names: list[str], conjunction: str = "and") -> str:
    """ "A", "A and B", "A, B and C"."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {conjunction} {names[-1]}"


def _names(devices: list[Device], conjunction: str = "and") -> str:
    return join_names([escape(d.name) for d in devices], conjunction)


def _end(handler_input: HandlerInput, speech: str):
    return handler_input.response_builder.speak(speech).set_should_end_session(True).response


def _listen(handler_input: HandlerInput, speech: str, reprompt: str = REPROMPT):
    return handler_input.response_builder.speak(speech).ask(reprompt).response


def _slot(handler_input: HandlerInput):
    intent = getattr(handler_input.request_envelope.request, "intent", None)
    return (getattr(intent, "slots", None) or {}).get(DEVICE_SLOT)


def _said(slot) -> str:
    """The words heard, from either envelope shape."""
    slot_value = getattr(slot, "slot_value", None)
    value = getattr(slot_value, "value", None) or getattr(slot, "value", None)
    return value.strip() if isinstance(value, str) else ""


def _resolved(slot) -> str:
    """The interaction model's canonical value, when Alexa matched one."""
    for holder in (slot, getattr(slot, "slot_value", None)):
        resolutions = getattr(holder, "resolutions", None)
        for authority in getattr(resolutions, "resolutions_per_authority", None) or []:
            code = getattr(authority.status, "code", None)
            if getattr(code, "value", code) != "ER_SUCCESS_MATCH":
                continue
            for wrapper in authority.values or []:
                if wrapper.value and wrapper.value.name:
                    return wrapper.value.name
    return ""


class _Asked(Exception):
    """Raised with the response that asks the user again."""

    def __init__(self, response) -> None:
        self.response = response


def _pick(
    handler_input: HandlerInput, devices: list[Device], example: Callable[[Device], str]
) -> Device:
    """The one device the request names, or raise _Asked with the question.

    Every question asks for a whole request again ("say, for example, turn on
    Home Geyser"): there's no slot elicitation, and a bare device name matches
    no intent reliably, so it could land on the wrong one.
    """
    slot = _slot(handler_input)
    said = _said(slot)
    if not said:
        prompt = f"Which device? For example, say {example(devices[0])}."
        raise _Asked(_listen(handler_input, prompt, prompt))

    # The canonical value first: it carries the interaction model's synonyms
    # ("water heater" -> "home geyser"). Then the words themselves.
    for phrase in (_resolved(slot), said):
        matches = find(phrase, devices) if phrase else []
        if len(matches) == 1:
            return matches[0]
        if matches:
            question = (
                f"Did you mean {_names(matches, 'or')}? Say, for example, {example(matches[0])}."
            )
            raise _Asked(_listen(handler_input, question, question))

    speech = (
        f"I don't know a device called {escape(said)}. I can switch {_names(devices)}. "
        f"Which one? Say, for example, {example(devices[0])}."
    )
    raise _Asked(
        _listen(handler_input, speech, f"Which one? For example, say {example(devices[0])}.")
    )


class _DeviceHandler(AbstractRequestHandler):
    """Shared by switching and status: read the devices, pick one, act."""

    intents: frozenset[str] = frozenset()

    def __init__(self, oh: OpenHABClient) -> None:
        self._oh = oh

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return any(is_intent_name(name)(handler_input) for name in self.intents)

    def handle(self, handler_input: HandlerInput):
        name = handler_input.request_envelope.request.intent.name
        try:
            devices = self._oh.devices()
            if not devices:
                return _end(handler_input, NO_DEVICES)
            device = _pick(handler_input, devices, lambda d: self.example(name, d))
            return _end(handler_input, self.act(name, device))
        except _Asked as asked:
            return asked.response
        except OpenHABUnavailable as exc:
            log.warning("openHAB unavailable during %s: %s", name, exc)
            return _end(handler_input, UNREACHABLE)

    def example(self, intent_name: str, device: Device) -> str:
        raise NotImplementedError

    def act(self, intent_name: str, device: Device) -> str:
        raise NotImplementedError


class SwitchHandler(_DeviceHandler):
    intents = frozenset({TURN_ON_INTENT, TURN_OFF_INTENT})

    def example(self, intent_name: str, device: Device) -> str:
        word = "on" if intent_name == TURN_ON_INTENT else "off"
        return f"turn {word} {escape(device.name)}"

    def act(self, intent_name: str, device: Device) -> str:
        target = ON if intent_name == TURN_ON_INTENT else OFF
        word = target.lower()
        # Sent even when openHAB already shows the target state: that state
        # can be stale, and ON to a relay that's on changes nothing.
        self._oh.command(device.item, target)
        log.info("%s %s (%s)", device.item, target, device.name)
        if device.state == target:
            return f"{escape(device.name)} was already {word}."
        return f"Turned {word} {escape(device.name)}."


class StatusHandler(_DeviceHandler):
    intents = frozenset({STATUS_INTENT})

    def example(self, intent_name: str, device: Device) -> str:
        return f"is {escape(device.name)} on"

    def act(self, intent_name: str, device: Device) -> str:
        name = escape(device.name)
        if device.state in (ON, OFF):
            return f"{name} is {device.state.lower()}."
        # NULL or UNDEF: never said as off.
        return f"openHAB doesn't know whether {name} is on right now."


class LaunchHandler(AbstractRequestHandler):
    def __init__(self, oh: OpenHABClient) -> None:
        self._oh = oh

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_request_type("LaunchRequest")(handler_input)

    def handle(self, handler_input: HandlerInput):
        try:
            devices = self._oh.devices()
        except OpenHABUnavailable as exc:
            # Still answer: the request that follows will say openHAB is down.
            log.warning("openHAB unavailable at launch: %s", exc)
            return _listen(handler_input, WELCOME_BLIND)
        if not devices:
            return _end(handler_input, NO_DEVICES)
        return _listen(handler_input, WELCOME.format(names=_names(devices)))


class HelpHandler(AbstractRequestHandler):
    def __init__(self, oh: OpenHABClient) -> None:
        self._oh = oh

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name(HELP_INTENT)(handler_input)

    def handle(self, handler_input: HandlerInput):
        try:
            devices = self._oh.devices()
        except OpenHABUnavailable as exc:
            log.warning("openHAB unavailable during help: %s", exc)
            devices = []
        if not devices:
            return _listen(handler_input, HELP_BLIND)
        first = escape(devices[0].name)
        return _listen(handler_input, HELP.format(names=_names(devices), first=first))


class StopHandler(AbstractRequestHandler):
    """Stop and cancel, and NavigateHome: on a screen device it means leave."""

    def can_handle(self, handler_input: HandlerInput) -> bool:
        return any(
            is_intent_name(name)(handler_input)
            for name in (STOP_INTENT, CANCEL_INTENT, NAVIGATE_HOME_INTENT)
        )

    def handle(self, handler_input: HandlerInput):
        return _end(handler_input, GOODBYE)


class FallbackHandler(AbstractRequestHandler):
    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_intent_name(FALLBACK_INTENT)(handler_input)

    def handle(self, handler_input: HandlerInput):
        return _listen(handler_input, FALLBACK)


class SessionEndedHandler(AbstractRequestHandler):
    def can_handle(self, handler_input: HandlerInput) -> bool:
        return is_request_type("SessionEndedRequest")(handler_input)

    def handle(self, handler_input: HandlerInput):
        # No speech is permitted in response to SessionEndedRequest.
        return handler_input.response_builder.response


class CatchAllExceptionHandler(AbstractExceptionHandler):
    def can_handle(self, handler_input: HandlerInput, exception: Exception) -> bool:
        return True

    def handle(self, handler_input: HandlerInput, exception: Exception):
        log.exception("unhandled error while serving request", exc_info=exception)
        return _end(handler_input, ERROR)


def build_skill(settings: Settings, oh: OpenHABClient):
    builder = SkillBuilder()
    # Setting this makes the SDK reject envelopes from any other skill.
    if settings.skill_id:
        builder.skill_id = settings.skill_id

    builder.add_request_handler(LaunchHandler(oh))
    builder.add_request_handler(SwitchHandler(oh))
    builder.add_request_handler(StatusHandler(oh))
    builder.add_request_handler(HelpHandler(oh))
    builder.add_request_handler(StopHandler())
    builder.add_request_handler(FallbackHandler())
    builder.add_request_handler(SessionEndedHandler())
    builder.add_exception_handler(CatchAllExceptionHandler())
    return builder.create()
