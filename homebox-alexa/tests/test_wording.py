"""The wording check: sample sentences run through /parse on the real model."""

import io
import json
from pathlib import Path

import httpx
import pytest
import respx

from homebox_alexa.config import get_settings
from homebox_alexa.records import Place
from homebox_alexa.wording import Case, _agrees, intents_of, load_cases, main, place_of, places_of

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
    assert "rename" in {intent.split("@")[0] for intent in intents}
    # Scored on what is renamed to what, so swapped names can't pass.
    renames = [c for c in cases if len(c.expected) == 1 and c.expected[0].startswith("rename@")]
    assert len(renames) >= 4
    # An answer to each kind of question the engine asks.
    asked = " ".join(c.asked for c in cases if c.expected[0] == "answer")
    for question in ("Where", " or the ", "Should I add it?", "How many", "How much"):
        assert question in asked
    # Places nested and shared: one named with its parent, one left to ask.
    tokens = {token for c in cases for token in c.expected}
    assert {
        "add@store room almirah",
        "add@which",
        "answer@store room almirah",
        "list@store room",
    } <= tokens


PLACES = [
    Place("store", "StoreRoom", None),
    Place("st-alm", "Almirah", "store"),
    Place("bed", "Bedroom", None),
    Place("bed-alm", "Almirah", "bed"),
    Place("fridge", "Refrigerator", None),
]
NEW = "What did you put away, use up, or want to find?"


def test_a_case_can_say_where_the_skill_should_end_up():
    cases = load_cases(
        "Add@Store Room Almirah, find | | I kept the saree in the storeroom almirah\n"
    )
    assert cases[0].expected == ["add@store room almirah", "find"]


@pytest.mark.parametrize(
    "said, where",
    [
        ("storeroom almirah", "store room almirah"),
        ("in the fridge", "refrigerator"),
        ("the almirah", "which"),
        ("the loft", "new"),
        ("", "none"),
    ],
)
def test_place_of_is_where_the_skill_would_end_up(said, where):
    assert place_of(said, PLACES) == where


def _add(name, place="", target=""):
    item = {"name": name, "quantity": None, "unit": "", "place": place, "category": "Other"}
    return {"intent": "add", "items": [item], "all": False, "target": target}


def test_places_of_follows_the_intents():
    reading = {
        "answer": "",
        "places": [],
        "requests": [
            _add("saree", target="storeroom almirah"),
            {"intent": "find", "items": [], "target": "drill"},
            {"intent": "list", "items": [], "target": "the store room"},
        ],
    }
    assert intents_of(reading, NEW) == ["add", "find", "list"]
    assert places_of(reading, NEW, PLACES) == ["store room almirah", "", "store room"]

    where = "Where are you keeping the saree?"
    answer = {"answer": "the almirah", "places": [], "requests": [_add("bread", "fridge")]}
    assert places_of(answer, where, PLACES) == ["which", "refrigerator"]
    per_item = {
        "answer": "",
        "places": [{"item": "a", "place": "fridge"}, {"item": "b", "place": "storeroom almirah"}],
        "requests": [],
    }
    assert places_of(per_item, where, PLACES) == ["refrigerator+store room almirah"]


def test_a_place_for_an_item_never_said_is_not_scored():
    said = "what all is there in the store room"
    invented = {
        "answer": "",
        "places": [{"item": "milk", "place": "store room"}],
        "requests": [{"intent": "list", "items": [], "target": "store room"}],
    }
    assert intents_of(invented, NEW, said) == ["list"]
    assert places_of(invented, NEW, PLACES, said) == ["store room"]
    assert intents_of(invented, NEW, "I kept the milk in the store room") == ["add", "list"]


def test_a_place_only_for_an_unsaid_item_is_scored_as_a_listing():
    said = "what all is there in the store room"
    reading = {"answer": "", "places": [{"item": "milk", "place": "Store Room"}], "requests": []}
    assert intents_of(reading, NEW, said) == ["list"]
    assert places_of(reading, NEW, PLACES, said) == ["store room"]


def test_an_undo_with_no_undo_word_is_not_scored():
    reading = {"answer": "", "places": [], "requests": [_add("suitcase", "attic")]}
    reading["requests"].insert(0, {"intent": "undo", "items": [], "target": ""})
    assert intents_of(reading, NEW, "I put the empty suitcase in the attic") == ["add"]
    assert intents_of(reading, NEW, "scratch that, the suitcase is in the attic") == [
        "undo",
        "add",
    ]


def test_an_unplaced_add_is_scored_at_the_place_the_sentence_names():
    shawl = {"answer": "", "places": [], "requests": [_add("shawl")]}
    said = "I put the shawl in the almirah in the store room"
    assert places_of(shawl, NEW, PLACES, said) == ["store room almirah"]
    assert places_of(shawl, NEW, PLACES) == ["none"]
    almirah = {"answer": "", "places": [], "requests": [_add("almirah")]}
    assert places_of(almirah, NEW, PLACES, "I bought a new almirah") == ["none"]


def test_an_answer_with_an_undo_is_scored_by_what_was_said():
    where = "Where are you keeping the saree?"
    answer = {
        "answer": "the fridge",
        "places": [],
        "requests": [{"intent": "undo", "items": [], "target": ""}],
    }
    assert places_of(answer, where, PLACES, "the fridge") == ["refrigerator"]
    assert places_of(answer, where, PLACES, "the fridge, no wait, undo") == ["refrigerator", ""]


TREE = [
    {
        "id": "store",
        "name": "StoreRoom",
        "type": "location",
        "children": [{"id": "st-alm", "name": "Almirah", "type": "location", "children": []}],
    },
    {
        "id": "bed",
        "name": "Bedroom",
        "type": "location",
        "children": [{"id": "bed-alm", "name": "Almirah", "type": "location", "children": []}],
    },
]


def _read(*requests) -> httpx.Response:
    reading = {"answer": "", "places": [], "requests": list(requests)}
    return httpx.Response(200, json={"ok": True, "reading": reading, "routed_via": "m"})


@respx.mock
def test_main_checks_places_against_the_households_own(token, monkeypatch, capsys):
    monkeypatch.setenv("HOMEBOX_URL", "http://hb.test")
    get_settings.cache_clear()
    tree = respx.get("http://hb.test/api/v1/entities/tree").mock(
        return_value=httpx.Response(200, json=TREE)
    )
    respx.post(f"http://127.0.0.1:8080/parse/{token}").mock(
        side_effect=[
            _read(_add("saree", target="storeroom almirah")),
            _read(_add("blanket", "Bedroom Almirah")),
            _read({"intent": "list", "items": [], "target": "the fridge"}),
        ]
    )
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            f"add@store room almirah | {NEW} | I kept my saree in the storeroom almirah\n"
            f"add@which | {NEW} | I kept the blanket in the almirah\n"
            f"list | {NEW} | what's in the fridge\n"
        ),
    )

    assert main([]) == 1

    out = capsys.readouterr().out.splitlines()
    assert out[0] == "ok: I kept my saree in the storeroom almirah"
    assert out[1] == (
        "MISMATCH expected=add@which got=add@bedroom almirah : I kept the blanket in the almirah"
    )
    assert out[3] == "ok: what's in the fridge"
    assert out[-1] == "2/3 as expected"
    assert tree.call_count == 1


@respx.mock
def test_main_without_place_cases_never_asks_homebox(token, monkeypatch, capsys):
    respx.post(f"http://127.0.0.1:8080/parse/{token}").mock(return_value=_read())
    monkeypatch.setattr("sys.stdin", io.StringIO("other | | play some music\n"))

    main([])

    assert all("hb.test" not in str(call.request.url) for call in respx.calls)


@respx.mock
def test_main_stops_when_place_cases_cannot_read_homebox(token, monkeypatch, capsys):
    monkeypatch.setenv("HOMEBOX_URL", "http://hb.test")
    get_settings.cache_clear()
    respx.get("http://hb.test/api/v1/entities/tree").mock(return_value=httpx.Response(401))
    monkeypatch.setattr("sys.stdin", io.StringIO(f"add@which | {NEW} | I kept it in the almirah\n"))

    assert main([]) == 2
    assert "can't read the places from Homebox" in capsys.readouterr().err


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


def test_a_rename_is_scored_on_what_is_renamed_to_what():
    reading = {
        "answer": "",
        "places": [],
        "requests": [
            {
                "intent": "rename",
                "items": [{"name": "Chilli", "place": "Refrigerator"}],
                "target": "the Green Chilli",
            }
        ],
    }
    said = "change the chilli in the fridge to green chilli"
    assert places_of(reading, "What did you put away, use up, or want to find?", [], said) == [
        "chilli>green chilli"
    ]


@pytest.mark.parametrize(
    ("said", "expected"),
    [("I bought green chilli", []), ("rename chilli to green chilli", ["rename"])],
)
def test_a_rename_counts_only_when_the_sentence_asks_for_one(said, expected):
    reading = {
        "answer": "",
        "places": [],
        "requests": [{"intent": "rename", "items": [{"name": "chilli"}], "target": "green chilli"}],
    }
    assert intents_of(reading, "Anything else?", said) == expected


def test_a_rename_token_matches_names_as_the_skill_does():
    # The model is told the household's names: a stored "Chillis" is the chilli.
    assert _agrees(["rename@chilli>green chilli"], ["rename@chillis>green chilli"])
    assert not _agrees(["rename@chilli>green chilli"], ["rename@green chilli>chilli"])
    assert not _agrees(["rename@chilli>green chilli"], ["rename@chilli>red chilli"])
