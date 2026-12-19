"""Alexa envelopes, real ask-sdk dispatch, and a stand-in worker, for tests."""

import json
import re
import threading
import time
from collections.abc import Callable

from ask_sdk_core.serialize import DefaultSerializer
from ask_sdk_model import RequestEnvelope

from homebox_alexa.jobs import Job, JobStore

SERIALIZER = DefaultSerializer()
SESSION_ID = "sess-1"


def _envelope(request: dict, attributes: dict | None = None) -> dict:
    return {
        "version": "1.0",
        "session": {
            "new": False,
            "sessionId": SESSION_ID,
            "application": {"applicationId": "app"},
            "attributes": attributes or {},
            "user": {"userId": "user-1"},
        },
        "context": {
            "System": {"application": {"applicationId": "app"}, "user": {"userId": "user-1"}}
        },
        "request": request,
    }


def launch() -> dict:
    return _envelope({"type": "LaunchRequest", "requestId": "r0", "locale": "en-IN"})


def intent(name: str, slots: dict[str, str] | None = None, attributes: dict | None = None):
    slot_objects = {
        slot: {
            "name": slot,
            "value": value,
            "confirmationStatus": "NONE",
            # Present on real requests; the handler reads it first.
            "slotValue": {"type": "Simple", "value": value},
        }
        for slot, value in (slots or {}).items()
    }
    return _envelope(
        {
            "type": "IntentRequest",
            "requestId": "r1",
            "locale": "en-IN",
            "intent": {"name": name, "confirmationStatus": "NONE", "slots": slot_objects},
        },
        attributes,
    )


def answer(text: str, attributes: dict | None = None) -> dict:
    return intent("AnswerIntent", {"text": text}, attributes)


def session_ended(reason: str = "EXCEEDED_MAX_REPROMPTS") -> dict:
    """What Alexa sends when a session ends without the skill ending it:
    nobody answered the reprompt, the user went to another skill, or an
    error. It carries the session attributes; no speech is allowed back."""
    return _envelope(
        {"type": "SessionEndedRequest", "requestId": "r2", "locale": "en-IN", "reason": reason}
    )


class Turn:
    """A dispatched turn, unwrapped into the bits the tests care about."""

    def __init__(self, response_envelope) -> None:
        self.attributes = response_envelope.session_attributes or {}
        response = response_envelope.response
        speech = response.output_speech
        self.speech = re.sub(r"</?speak>", "", speech.ssml).strip() if speech else ""
        self.ends_session = bool(response.should_end_session)
        self.directives = response.directives or []

    @property
    def listens(self) -> bool:
        """True when the turn elicits AnswerIntent's free-text slot."""
        return any(
            getattr(d, "object_type", None) == "Dialog.ElicitSlot"
            and d.slot_to_elicit == "text"
            and d.updated_intent is not None
            and d.updated_intent.name == "AnswerIntent"
            for d in self.directives
        )


def dispatch(skill, envelope: dict) -> Turn:
    request = SERIALIZER.deserialize(json.dumps(envelope), RequestEnvelope)
    return Turn(skill.invoke(request, None))


class Session:
    """Carries session attributes from turn to turn, as Alexa does."""

    def __init__(self, skill) -> None:
        self.skill = skill
        self.attributes: dict = {}

    def _send(self, envelope: dict) -> Turn:
        envelope["session"]["attributes"] = dict(self.attributes)
        turn = dispatch(self.skill, envelope)
        self.attributes = turn.attributes
        return turn

    def launch(self) -> Turn:
        return self._send(launch())

    def answer(self, text: str) -> Turn:
        return self._send(answer(text))

    def intent(self, name: str, **slots: str) -> Turn:
        return self._send(intent(name, slots))

    def end(self, reason: str = "EXCEEDED_MAX_REPROMPTS") -> Turn:
        return self._send(session_ended(reason))


def item(name, quantity=None, unit="", place="", category="Groceries", all_=False) -> dict:
    return {
        "name": name,
        "quantity": quantity,
        "unit": unit,
        "place": place,
        "category": category,
        "all": all_,
    }


def request(intent: str, *items: dict, target: str = "") -> dict:
    return {"intent": intent, "items": list(items), "target": target}


def reading(*requests: dict, answer: str = "", places: list[tuple[str, str]] = ()) -> dict:
    """A worker result: what the model read a sentence into."""
    return {
        "ok": True,
        "reading": {
            "answer": answer,
            "places": [{"item": name, "place": place} for name, place in places],
            "requests": list(requests),
        },
        "routed_via": "m",
        "reason": "",
        "model_seconds": 0.1,
    }


def worker_replies(
    store: JobStore,
    result: dict,
    delay_s: float = 0,
    before_publish: Callable[[], None] | None = None,
) -> tuple[threading.Thread, list[Job]]:
    """Stands in for the worker container: take one job, publish ``result``."""
    seen: list[Job] = []

    def run() -> None:
        job = store.take(timeout_s=3)
        if job is None:
            return
        seen.append(job)
        if delay_s:
            time.sleep(delay_s)
        if before_publish:
            before_publish()
        store.publish(job.id, result)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, seen
