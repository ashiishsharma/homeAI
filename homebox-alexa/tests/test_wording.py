"""The wording check: sample sentences run through /parse on the real model."""

import io
import json
from pathlib import Path

import httpx
import pytest
import respx

from homebox_alexa.config import get_settings
from homebox_alexa.wording import Case, intents_of, load_cases, main

ROOT = Path(__file__).resolve().parents[1]


def test_cases_are_loaded():
    cases = load_cases(
        "# c\n"
        "\n"
        "list | | what all I have in my kitchen\n"
        "answer | Where are you keeping the milk? | fridge\n"
        "Use, ADD | Anything else? | I finished the milk and bought two more\n"
    )
    assert [c.expected for c in cases] == [["list"], ["answer"], ["use", "add"]]
    assert cases[0] == Case(["list"], "", "what all I have in my kitchen")
    assert cases[1].asked == "Where are you keeping the milk?"


def test_a_malformed_case_names_its_line():
    with pytest.raises(ValueError, match="line 2"):
        load_cases("list | | what's in the fridge\nfind where is the drill\n")


def test_intents_of_a_reading():
    where = "Where are you keeping the milk?"
    assert intents_of(
        {"answer": "", "places": [], "requests": [{"intent": "use"}, {"intent": "add"}]}, where
    ) == ["use", "add"]
    assert intents_of(
        {"answer": "", "places": [{"item": "milk", "place": "Refrigerator"}], "requests": []},
        where,
    ) == ["answer"]
    assert intents_of(
        {"answer": "Refrigerator", "places": [], "requests": [{"intent": "add"}]}, where
    ) == ["answer", "add"]
    assert intents_of({}, where) == []


def test_intents_are_scored_as_the_skill_acts_on_them():
    asked = "What did you put away, use up, or want to find?"
    jam = {
        "answer": "",
        "places": [{"item": "jam", "place": "Pantry"}],
        "requests": [{"intent": "find", "items": [], "target": "eggs"}],
    }
    assert intents_of(jam, asked) == ["add", "find"]
    split = {
        "answer": "",
        "places": [],
        "requests": [
            {"intent": "add", "items": [{"name": "milk", "place": ""}], "target": ""},
            {"intent": "add", "items": [{"name": "eggs", "place": ""}], "target": ""},
        ],
    }
    assert intents_of(split, asked) == ["add"]


@pytest.mark.parametrize(
    "asked",
    [
        "",
        "What did you put away, use up, or want to find?",
        "What else did you buy?",
        "What else did you use up?",
        "Anything else?",
    ],
)
def test_an_answer_after_an_open_question_is_not_counted(asked):
    # The skill ignores an answer when no follow-up question waits, so the
    # check does too; a request the model left out still shows.
    reading = {"answer": "Pantry", "places": [], "requests": [{"intent": "find"}]}
    assert intents_of(reading, asked) == ["find"]


def test_the_shipped_cases_cover_the_spec():
    cases = load_cases((ROOT / "deploy" / "wording.txt").read_text())
    assert len(cases) >= 40
    assert any(c.expected == ["answer"] for c in cases)
    assert sum(len(c.expected) >= 2 for c in cases) >= 3
    assert any("what all" in c.sentence.lower() for c in cases)
    assert any("dahi" in c.sentence.lower() for c in cases)
    assert any(c.expected == ["other"] for c in cases)
    intents = {intent for c in cases for intent in c.expected}
    assert {"add", "use", "list", "find", "undo", "done", "help", "other", "answer"} <= intents
    # An answer to each kind of question the engine asks.
    asked = " ".join(c.asked for c in cases if c.expected[0] == "answer")
    for question in ("Where", " or the ", "Should I add it?", "How many", "How much"):
        assert question in asked


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("ENDPOINT_TOKEN", "t0ken")
    get_settings.cache_clear()
    yield "t0ken"
    get_settings.cache_clear()


def _reply(*intents: str, answer: str = "") -> httpx.Response:
    requests = [{"intent": i, "items": [], "target": ""} for i in intents]
    reading = {"answer": answer, "places": [], "requests": requests}
    return httpx.Response(200, json={"ok": True, "reading": reading, "routed_via": "m"})


@respx.mock
def test_main_reports_each_case_and_fails_on_a_mismatch(token, monkeypatch, capsys):
    route = respx.post(f"http://127.0.0.1:8080/parse/{token}").mock(
        side_effect=[
            _reply("list"),
            _reply("find"),
            httpx.Response(200, json={"ok": False, "reading": {}, "reason": "timeout"}),
        ]
    )
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            "list | | what all I have in my kitchen\n"
            "answer | Where are you keeping the milk? | fridge\n"
            "add | | I bought milk\n"
        ),
    )

    assert main([]) == 1

    out = capsys.readouterr().out.splitlines()
    assert out[0] == "ok: what all I have in my kitchen"
    assert out[1] == "MISMATCH expected=answer got=find : fridge"
    # What the model read, so a miss can be understood without a re-run.
    assert json.loads(out[2].removeprefix("  read: ")) == {
        "answer": "",
        "places": [],
        "requests": [{"intent": "find", "items": [], "target": ""}],
    }
    assert out[3] == "MISMATCH expected=add got=failed(timeout) : I bought milk"
    assert out[-1] == "1/3 as expected"
    sent = json.loads(route.calls[1].request.content)
    assert sent == {"utterance": "fridge", "asked": "Where are you keeping the milk?"}


@respx.mock
def test_main_passes_when_every_case_matches(token, monkeypatch, capsys):
    respx.post(f"http://127.0.0.1:8080/parse/{token}").mock(
        side_effect=[_reply("use", "add"), httpx.Response(504)]
    )
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            "use,add | | I finished the milk and bought more\nlist | | what's in the attic\n"
        ),
    )
    assert main([]) == 1
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "MISMATCH expected=list got=failed(HTTP 504) : what's in the attic",
        "1/2 as expected",
    ]

    respx.post(f"http://127.0.0.1:8080/parse/{token}").mock(side_effect=[_reply("use", "add")])
    monkeypatch.setattr(
        "sys.stdin", io.StringIO("use,add | | I finished the milk and bought more\n")
    )
    assert main([]) == 0
