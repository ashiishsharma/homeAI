"""The wording check: sample sentences through /parse, on the real model.

Each case says what a sentence should be read as, given what was just
asked. The check sends it through the same queue and worker as a turn and
compares the reading's intents, so a model or prompt change that breaks a
way of putting things shows up before anyone says it to the Echo. Under each
mismatch it prints the reading itself. It never writes to Homebox.

Run it inside the api container, where the token and port are known::

    docker compose exec -T api python -m homebox_alexa.wording < deploy/wording.txt

The cases file has one case per line, ``expected | asked | sentence``:
``expected`` is comma-separated (``list``, ``use,add``, ``answer``,
``answer,add``), where ``answer`` means the reading answered the question
(an answer or a place per item). As in the skill, an answer counts only
after a follow-up question, never after an open one ("Anything else?") or
nothing. ``asked`` may be empty. Blank lines and lines starting with ``#``
are skipped.
"""

import json
import sys
from dataclasses import dataclass

import httpx

from .config import get_settings
from .skill import OPEN_QUESTIONS, planned_requests

BASE_URL = "http://127.0.0.1:8080"


@dataclass
class Case:
    expected: list[str]
    asked: str
    sentence: str


def load_cases(text: str) -> list[Case]:
    cases = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|", 2)
        if len(parts) != 3 or not parts[0].strip() or not parts[2].strip():
            raise ValueError(f"line {number}: expected 'intents | asked | sentence': {line}")
        expected = [intent.strip().lower() for intent in parts[0].split(",") if intent.strip()]
        cases.append(Case(expected, parts[1].strip(), parts[2].strip()))
    return cases


def intents_of(reading: dict, asked: str) -> list[str]:
    """``answer`` if the reading answered the question, then each request's intent.

    Scored as the skill acts on the reading: an answer after an open
    question, or after nothing, is ignored, and the requests are the ones
    ``skill.planned_requests`` makes of it.
    """
    follow_up = bool(asked) and asked not in OPEN_QUESTIONS
    answered = follow_up and bool(reading.get("answer") or reading.get("places"))
    intents = ["answer"] if answered else []
    return intents + [r["intent"] for r in planned_requests(reading, asked, follow_up)]


def _read(client: httpx.Client, url: str, case: Case) -> tuple[list[str] | str, dict | None]:
    """The intents the model read, or why there are none, and the reading itself."""
    response = client.post(url, json={"utterance": case.sentence, "asked": case.asked})
    if response.status_code != 200:
        return f"failed(HTTP {response.status_code})", None
    body = response.json()
    if not body.get("ok"):
        return f"failed({body.get('reason') or 'unknown'})", None
    reading = body.get("reading") or {}
    return intents_of(reading, case.asked), reading


def main(argv: list[str] | None = None) -> int:
    """Run the cases on stdin; an optional argument is the api's base URL."""
    args = sys.argv[1:] if argv is None else argv
    settings = get_settings()
    base = (args[0] if args else BASE_URL).rstrip("/")
    token = settings.endpoint_token
    url = f"{base}/parse/{token}" if token else f"{base}/parse"

    cases = load_cases(sys.stdin.read())
    passed = 0
    with httpx.Client(timeout=settings.lan_wait_s + 5) as client:
        for case in cases:
            got, reading = _read(client, url, case)
            if got == case.expected:
                passed += 1
                print(f"ok: {case.sentence}", flush=True)
            else:
                shown = got if isinstance(got, str) else ",".join(got) or "nothing"
                expected = ",".join(case.expected)
                print(f"MISMATCH expected={expected} got={shown} : {case.sentence}", flush=True)
                if reading is not None:
                    # What the model read, whole: a miss needs it to be understood.
                    print(f"  read: {json.dumps(reading)}", flush=True)
    print(f"{passed}/{len(cases)} as expected")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
