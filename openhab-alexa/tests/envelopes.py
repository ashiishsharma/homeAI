"""Alexa envelopes, dispatched through the real ask-sdk skill."""

import json
import re

from ask_sdk_core.serialize import DefaultSerializer
from ask_sdk_model import RequestEnvelope

SERIALIZER = DefaultSerializer()
APPLICATION_ID = "app"


def _envelope(request: dict) -> dict:
    return {
        "version": "1.0",
        "session": {
            "new": True,
            "sessionId": "sess-1",
            "application": {"applicationId": APPLICATION_ID},
            "attributes": {},
            "user": {"userId": "user-1"},
        },
        "context": {
            "System": {
                "application": {"applicationId": APPLICATION_ID},
                "user": {"userId": "user-1"},
            }
        },
        "request": request,
    }


def launch() -> dict:
    return _envelope({"type": "LaunchRequest", "requestId": "r0", "locale": "en-IN"})


def _resolutions(code: str, value: str | None) -> dict:
    authority = {
        "authority": f"amzn1.er-authority.echo-sdk.{APPLICATION_ID}.DEVICE",
        "status": {"code": code},
    }
    if value is not None:
        authority["values"] = [{"value": {"name": value, "id": value.upper().replace(" ", "_")}}]
    return {"resolutionsPerAuthority": [authority]}


def intent(
    name: str,
    slots: dict[str, str | None] | None = None,
    resolved: dict[str, str] | None = None,
    unresolved: tuple[str, ...] = (),
) -> dict:
    """An IntentRequest. ``resolved`` gives a slot an entity-resolution
    match (its canonical value); ``unresolved`` marks ER_SUCCESS_NO_MATCH.
    A slot given as None is sent empty, as Alexa sends an unfilled one."""
    slot_objects = {}
    for slot, value in (slots or {}).items():
        obj: dict = {"name": slot, "confirmationStatus": "NONE"}
        if value is not None:
            obj["value"] = value
            obj["slotValue"] = {"type": "Simple", "value": value}
            resolutions = None
            if resolved and slot in resolved:
                resolutions = _resolutions("ER_SUCCESS_MATCH", resolved[slot])
            elif slot in unresolved:
                resolutions = _resolutions("ER_SUCCESS_NO_MATCH", None)
            if resolutions:
                # Real requests carry them in both places.
                obj["resolutions"] = resolutions
                obj["slotValue"]["resolutions"] = resolutions
        slot_objects[slot] = obj
    return _envelope(
        {
            "type": "IntentRequest",
            "requestId": "r1",
            "locale": "en-IN",
            "intent": {"name": name, "confirmationStatus": "NONE", "slots": slot_objects},
        }
    )


def session_ended(reason: str = "USER_INITIATED") -> dict:
    return _envelope(
        {"type": "SessionEndedRequest", "requestId": "r2", "locale": "en-IN", "reason": reason}
    )


def _text(speech) -> str:
    return re.sub(r"</?speak>", "", speech.ssml).strip() if speech else ""


class Turn:
    """A dispatched turn, unwrapped into the bits the tests care about."""

    def __init__(self, response_envelope) -> None:
        response = response_envelope.response
        self.speech = _text(response.output_speech)
        self.reprompt = _text(response.reprompt.output_speech) if response.reprompt else ""
        self.ends_session = bool(response.should_end_session)

    @property
    def listens(self) -> bool:
        return not self.ends_session and bool(self.reprompt)


def dispatch(skill, envelope: dict) -> Turn:
    request = SERIALIZER.deserialize(json.dumps(envelope), RequestEnvelope)
    return Turn(skill.invoke(request, None))
