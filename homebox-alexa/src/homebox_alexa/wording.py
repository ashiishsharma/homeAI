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

An intent may also say where the skill should end up: ``add@store room
almirah``, ``list@refrigerator``, ``answer@which``. That is the place as the
skill would say it, or ``which`` (it would ask which one), ``new`` (Homebox
has no such place) or ``none`` (no place was said), read with the skill's
own matcher against the household's places. Only then are the places read
from Homebox, and only read.
"""

import json
import sys
from dataclasses import dataclass

import httpx

from .config import get_settings
from .engine import display
from .homebox import HomeboxClient, HomeboxUnavailable
from .matching import match_places, place_phrase, same_name
from .records import Place
from .skill import OPEN_QUESTIONS, planned_requests, with_place_said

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


def intents_of(reading: dict, asked: str, said: str = "") -> list[str]:
    """``answer`` if the reading answered the question, then each request's intent.

    Scored as the skill acts on the reading: an answer after an open
    question, or after nothing, is ignored, and the requests are the ones
    ``skill.planned_requests`` makes of it.
    """
    follow_up = bool(asked) and asked not in OPEN_QUESTIONS
    answered = follow_up and bool(reading.get("answer") or reading.get("places"))
    intents = ["answer"] if answered else []
    planned = planned_requests(reading, asked, follow_up, said)
    return intents + [r["intent"] for r in planned]


def place_of(said: str, places: list[Place]) -> str:
    """Where the skill would end up with a spoken place: the place as it
    would say it, ``which``, ``new`` or ``none``."""
    if not said.strip():
        return "none"
    found = match_places(said, places)
    if not found:
        return "new"
    if len(found) > 1:
        return "which"
    return place_phrase(found[0], places).removeprefix("the ")


def places_of(reading: dict, asked: str, places: list[Place], said: str = "") -> list[str]:
    """The place each of ``intents_of``'s intents names, in the same order:
    the answer's (one per item when each has its own), each add's or use's
    items', each listing's; "" for an intent that names none. A rename has
    what it renames to what instead, "chilli>green chilli", so a reading
    with the names swapped doesn't pass."""
    follow_up = bool(asked) and asked not in OPEN_QUESTIONS
    out = []
    if follow_up and (reading.get("answer") or reading.get("places")):
        placed = [p for p in reading.get("places") or [] if isinstance(p, dict)]
        given = [str(p.get("place") or "") for p in placed] or [str(reading.get("answer") or "")]
        out.append("+".join(place_of(text, places) for text in given))
    requests = planned_requests(reading, asked, follow_up, said)
    if not follow_up:
        requests = with_place_said(requests, said, places)
    for request in requests:
        if request["intent"] in ("add", "use"):
            each = [place_of(str(i.get("place") or ""), places) for i in request["items"]]
            out.append("+".join(dict.fromkeys(each)))
        elif request["intent"] == "list":
            out.append(place_of(request["target"], places))
        elif request["intent"] == "rename":
            old = str((request["items"] or [{}])[0].get("name") or "")
            out.append(f"{display(old).lower()}>{display(request['target']).lower()}")
        else:
            out.append("")
    return out


def _agrees(expected: list[str], got: list[str]) -> bool:
    """A token with a place must match exactly; one without, by intent. A
    rename's names match as the skill matches them ("Chillies" is chilli)."""
    if len(expected) != len(got):
        return False
    return all(_token_agrees(e, g) for e, g in zip(expected, got))


def _token_agrees(e: str, g: str) -> bool:
    if "@" not in e:
        return e == g.split("@")[0]
    if not e.startswith("rename@") or not g.startswith("rename@"):
        return e == g
    old_e, _, new_e = e.removeprefix("rename@").partition(">")
    old_g, _, new_g = g.removeprefix("rename@").partition(">")
    return same_name(old_e, old_g) and same_name(new_e, new_g)


def _read(client: httpx.Client, url: str, case: Case) -> tuple[list[str] | str, dict | None]:
    """The intents the model read, or why there are none, and the reading itself."""
    response = client.post(url, json={"utterance": case.sentence, "asked": case.asked})
    if response.status_code != 200:
        return f"failed(HTTP {response.status_code})", None
    body = response.json()
    if not body.get("ok"):
        return f"failed({body.get('reason') or 'unknown'})", None
    reading = body.get("reading") or {}
    return intents_of(reading, case.asked, case.sentence), reading


def main(argv: list[str] | None = None) -> int:
    """Run the cases on stdin; an optional argument is the api's base URL."""
    args = sys.argv[1:] if argv is None else argv
    settings = get_settings()
    base = (args[0] if args else BASE_URL).rstrip("/")
    token = settings.endpoint_token
    url = f"{base}/parse/{token}" if token else f"{base}/parse"

    cases = load_cases(sys.stdin.read())
    places: list[Place] = []
    if any("@" in token for case in cases for token in case.expected):
        try:
            places = HomeboxClient(settings).places()
        except HomeboxUnavailable as exc:
            print(
                f"can't read the places from Homebox for the place checks: {exc}", file=sys.stderr
            )
            return 2
    passed = 0
    with httpx.Client(timeout=settings.lan_wait_s + 5) as client:
        for case in cases:
            got, reading = _read(client, url, case)
            if reading is not None and any("@" in token for token in case.expected):
                where = places_of(reading, case.asked, places, case.sentence)
                got = [f"{i}@{w}" if w else i for i, w in zip(got, where)]
            if isinstance(got, list) and _agrees(case.expected, got):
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
